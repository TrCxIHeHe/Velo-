# Production deployment (Stage 1)

**Audience:** the operator deploying the Velo backend to an OCI compute instance.
**Files:**
- `backend/docker/docker-compose.prod.yml`: the stack, standalone;
- `backend/docker/Caddyfile`: TLS proxy and maintenance switch;
- `backend/docker/prod.env.example`: non-secret settings.

**Related:**
- `docs/deployment/environment.md` (every setting);
- `docs/runbooks/secret-rotation.md`;
- `docs/release/stage1-checklist.md` (evidence record, created in step 11).

Nothing in this document has been run against live infrastructure by the change that added it. Every command is for the operator to run, and every evidence item must be captured on the real host.

## 1. What runs where

| Service | Image | Networks | Published ports | Notes |
|---|---|---|---|---|
| `caddy` | `caddy:2.8-alpine` | `edge` (fixed IP `172.30.0.10`) | **80, 443/tcp, 443/udp**: the only published ports | TLS (automatic certificates), 1 MB body limit, timeouts, maintenance switch, hides `/docs`, `/redoc` and `/openapi.json` |
| `backend` | `velo-backend:<git SHA>` (built with `REQUIREMENTS=prod`) | `edge`, `data` | none (`expose: 8000`) | Uvicorn with `--proxy-headers --forwarded-allow-ips 172.30.0.10`. Runs as non-root with all capabilities dropped. |
| `postgres` | `postgres:16-alpine` | `data` only | none | Password from a secret file, SCRAM authentication, data in volume `velo_pgdata` |
| `redis` | `redis:7-alpine` | `data` only | none | `requirepass` from a secret file (fed through stdin, never in argv). No persistence. |

`data` is an **internal** Docker network. It has no gateway, so Postgres and Redis can neither be reached from outside nor reach out. The backend's outbound traffic (Firebase Auth and FCM) goes through `edge`.

The Stage 1 capability flags are fixed in the compose file: `PAYMENTS_PROVIDER=simulated`, `HARDWARE_ENABLED=false` and `RELEASE_STAGE=1`. The backend refuses to start if they are changed to anything this release does not allow.

## 2. OCI network rules
Apply these to the instance's **Network Security Group** (preferred) or the subnet's **security list**. Remove every other ingress rule, including the default rules for 5432, 6379, 8000 and 8080 if an earlier deployment opened them.

| Direction | Protocol / port | Source / destination | Why |
|---|---|---|---|
| Ingress | TCP 443 | 0.0.0.0/0 | HTTPS API |
| Ingress | UDP 443 | 0.0.0.0/0 | HTTP/3 (optional, remove if not wanted) |
| Ingress | TCP 80 | 0.0.0.0/0 | Certificate issuance and the HTTP→HTTPS redirect |
| Ingress | TCP 22 | **admin IP/32 only** | SSH |
| Egress | TCP 443 | 0.0.0.0/0 | Firebase, FCM, certificate authority, image pulls |
| Egress | TCP and UDP 53, UDP 123 | the VCN resolver / 0.0.0.0/0 | DNS and NTP |

**Never** add ingress rules for 5432 (Postgres), 6379 (Redis), 8000 (backend) or 8080 (Adminer, which is development only).

## 3. Host firewall
Docker publishes ports through its own iptables chains. Traffic to containers is **forwarded** and never passes the host `INPUT` chain, so host-level tools such as `ufw` do **not** filter it. Filter it in the `DOCKER-USER` chain instead, which Docker evaluates first and never overwrites.

Replace `<ext_if>` with the public interface (`ip -br addr`; typically `ens3`, or `enp0s6` on Ampere A1).

```bash
EXT=<ext_if>
sudo iptables -I DOCKER-USER 1 -i "$EXT" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
sudo iptables -I DOCKER-USER 2 -i "$EXT" -p tcp -m conntrack --ctorigdstport 80  --ctdir ORIGINAL -j RETURN
sudo iptables -I DOCKER-USER 3 -i "$EXT" -p tcp -m conntrack --ctorigdstport 443 --ctdir ORIGINAL -j RETURN
sudo iptables -I DOCKER-USER 4 -i "$EXT" -p udp -m conntrack --ctorigdstport 443 --ctdir ORIGINAL -j RETURN
sudo iptables -I DOCKER-USER 5 -i "$EXT" -j DROP
sudo iptables -L DOCKER-USER -n -v --line-numbers      # record in the checklist
sudo netfilter-persistent save                          # Ubuntu: package iptables-persistent
```

On the host `INPUT` chain, allow only SSH from the admin IP plus established traffic. Oracle's Ubuntu images ship `/etc/iptables/rules.v4` with a default `REJECT`, so check that SSH remains allowed **before** saving.

After a reboot, confirm that the `DOCKER-USER` rules are still present.

## 4. One-time host setup
1. **Install** Docker Engine and the Compose plugin from Docker's apt repository, then `sudo systemctl enable --now docker`.
2. **Get the code** at the release commit:
   ```bash
   sudo git clone <repo-url> /opt/velo && cd /opt/velo && sudo git checkout <release SHA>
   ```
3. **Non-secret settings:**
   ```bash
   sudo install -d -m 0700 -o root -g root /etc/velo
   sudo cp backend/docker/prod.env.example /etc/velo/compose.env
   sudo chmod 0600 /etc/velo/compose.env
   sudoedit /etc/velo/compose.env
   ```
   Set `VELO_IMAGE_TAG` to the release SHA, plus `VELO_DOMAIN`, `VELO_ACME_EMAIL`, `FIREBASE_PROJECT_ID`, `JWT_KEY_ID` and the exact `CORS_ORIGINS`. Point the domain's DNS A record at the instance's public IP.
4. **Secret files.** Each is one file named exactly as below. Generate them on the host, run as root, and never paste them into a terminal that logs:
   ```bash
   sudo -s
   umask 077 && cd /etc/velo
   PG=$(openssl rand -hex 32); RD=$(openssl rand -hex 32)      # hex: no URL/config escaping issues
   printf '%s' "$PG" > postgres_password
   printf 'postgresql+asyncpg://velo:%s@postgres:5432/velo' "$PG" > database_url
   printf '%s' "$RD" > redis_password
   printf 'redis://:%s@redis:6379/0' "$RD" > redis_url
   python3 -c 'import secrets; print(secrets.token_urlsafe(48), end="")' > ride_token_secret
   openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out jwt_private_key
   openssl rsa -in jwt_private_key -pubout -out jwt_public_key
   cp /path/to/firebase-service-account.json firebase_service_account.json
   unset PG RD
   chmod 0444 postgres_password database_url redis_password redis_url ride_token_secret \
              jwt_private_key jwt_public_key firebase_service_account.json
   exit
   ```
   Why the permissions are set this way:
   - Compose mounts secret files with their host permissions, and the containers read them as non-root users (`appuser`, `postgres`, `redis`). That is why the files are `0444`.
   - Protection on the host comes from the directory: `/etc/velo` is `0700 root`, so no other host user can open the files.
   - If `POSTGRES_USER` or `POSTGRES_DB` in `compose.env` differ from `velo`, use the same values in `database_url`.
5. **Validate the configuration.** This makes no changes and needs no running containers.
   ```bash
   cd /opt/velo/backend/docker
   C="docker compose --env-file /etc/velo/compose.env -f docker-compose.prod.yml"
   $C config --quiet && echo "compose config OK"
   ```

Every later command in this document uses `$C` as defined in step 5.
6. **Operator scripts.** `backend/scripts/` is deliberately not in the image (the Dockerfile copies only `app/` and `alembic/`). Run a script in a one-off backend container, with the checked-out scripts mounted read-only. The container gets the same secrets and networks as the backend, and Postgres must already be running.
   ```bash
   S="$C run --rm --no-deps -v /opt/velo/backend/scripts:/app/scripts:ro backend"
   $S python scripts/verify_stage1_config.py --check-db
   ```
   Every later script command in this document uses `$S`.

## 5. First deployment (empty database)
```bash
$C build backend
docker image inspect "velo-backend:$(grep ^VELO_IMAGE_TAG= /etc/velo/compose.env | cut -d= -f2)" --format '{{.Id}}'   # record digest
$C up -d postgres redis
$C run --rm backend alembic upgrade <release migration revision>     # explicit target, never bare "head"
$C up -d caddy
$C exec caddy touch /etc/caddy/maintenance/enabled                    # keep traffic out while validating
$C up -d backend
$C ps                                                                 # all services healthy
$C exec backend curl -fsS http://localhost:8000/api/v1/health
$C logs backend | grep "starting up"                                  # environment, stage and modes, no secrets
$C exec caddy rm /etc/caddy/maintenance/enabled                       # open traffic
```

For Stage 1, the release migration revision is `20261212_0003`. Before opening traffic, run `$S python scripts/verify_stage1_config.py --check-db` (§4 step 6). It must print `READY`.

After traffic is open, a new database has no users, no admin and no docks. Continue with:
1. §11: the first production admin;
2. §12: the demo docks, demo inventory and dock-pair fares;
3. the smoke test in `docs/release/stage1-checklist.md` §6.

Opening traffic before these steps is safe on an empty database: with no docks there is nothing to ride, and simulated top-ups are limited to `DEMO_USER_ALLOWLIST`.

## 6. Cutover from an existing deployment (mandatory procedure)
Rolling or blue-green overlap is **forbidden**: old instances that write Float balances must never run alongside the new code.

1. **Maintenance on:** `$C exec caddy touch /etc/caddy/maintenance/enabled`. Every `/api/*` request now returns 503 `MAINTENANCE`.
2. **Stop every old writer:** old backend containers, workers, cron jobs and scripts. If the old deployment used `backend/docker/docker-compose.yml`, stop that whole stack. It publishes 5432, 6379, 8000 and 8080 and must not stay up.
   ```bash
   (cd /opt/velo-old/backend/docker && docker compose stop backend)
   ```
   Then confirm that no application sessions remain:
   ```sql
   SELECT pid, usename, application_name, client_addr, state
   FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid();
   ```
   It must return zero rows. Record the output.
3. **Back up and verify** (section 8): a `pg_dump -Fc` of the **current** database, `pg_restore --list`, and the isolated restore drill with row counts.
4. **Move the data**, only when the old database lives in the old development stack. The Compose project changes (`docker` → `velo`), so the new stack starts with a new, empty volume `velo_pgdata`.
   ```bash
   $C up -d postgres redis
   $C exec -T postgres pg_restore -U velo -d velo --no-owner --role=velo < /var/backups/velo/pre-upgrade-<ts>.dump
   ```
   Then stop and remove the old stack, including Adminer.
5. **Migrate** to the explicit target: `$C run --rm backend alembic upgrade 20261212_0003`. Save the full output. Migration `20261212_0002` prints `legacy TOPUP ledger rows relabelled LEGACY_TOPUP (SIMULATED): <n>`; record `<n>` in the checklist and check it as described in §13.
6. **Reconcile.** Run both read-only reports and get sign-off on their output. The reconciliation report writes JSON and CSV files, so give it a host directory that the container user can write to. Without one, the files are lost when the one-off container is removed.
   ```bash
   APPUID=$($C run --rm --no-deps backend id -u)        # the image's appuser
   sudo install -d -m 0700 -o "$APPUID" -g "$APPUID" /var/backups/velo/reconciliation
   $C run --rm --no-deps -v /opt/velo/backend/scripts:/app/scripts:ro \
     -v /var/backups/velo/reconciliation:/out backend \
     python scripts/money_reconciliation_report.py --out-dir /out
   $S python scripts/audit_invariants.py
   ```
7. **Deploy and validate while maintenance is still on:** `$C up -d backend`, then:
   - `$S python scripts/verify_stage1_config.py --check-db`;
   - if the database has no admin yet, promote one (§11), using a user who already exists from before the upgrade;
   - if the demo docks do not exist yet, create them (§12);
   - health from inside the container;
   - a smoke test as an allowlisted demo user. Run it from a host that can reach the backend directly, for example `$C exec backend curl …`, because `/api/*` is in maintenance at the edge.
8. **Resume traffic:** `$C exec caddy rm /etc/caddy/maintenance/enabled`.

**Rollback** means restoring the pre-upgrade dump (section 8) and redeploying the previous image tag. After paise-only writes have happened, an Alembic downgrade would lose data, so do not use one in production.

## 7. Evidence: exposed ports
Capture all of these and paste them into the release checklist.

**From a machine outside OCI** (not the admin IP, so port 22 should not appear either):
```bash
nmap -Pn -p- --open <public-ip>              # expected: 80/tcp, 443/tcp only
nmap -Pn -sU -p 443,5432,6379 <public-ip>    # 443/udp open|filtered; 5432 and 6379 not open
nmap -Pn -p 5432,6379,8000,8080 <public-ip>  # expected: all filtered or closed
```

**On the host:**
```bash
sudo ss -tlnup                       # only docker-proxy on :80 and :443 (plus sshd :22)
$C ps --format '{{.Service}} {{.Ports}}'
docker port velo-postgres-1; docker port velo-redis-1; docker port velo-backend-1   # all empty
sudo iptables -L DOCKER-USER -n -v --line-numbers
```

**TLS and redirect:**
```bash
curl -sSI http://<domain>/api/v1/health | head -3      # redirect to https
curl -sS https://<domain>/api/v1/health                # {"success":true,...}
curl -s -o /dev/null -w '%{http_code}\n' https://<domain>/openapi.json   # 404
```

## 8. Backups and restore drill
```bash
sudo install -d -m 0700 /var/backups/velo
TS=$(date -u +%Y%m%d%H%M%S)
$C exec -T postgres pg_dump -U velo -d velo -Fc > /var/backups/velo/pre-upgrade-$TS.dump
pg_restore --list /var/backups/velo/pre-upgrade-$TS.dump > /dev/null && echo "archive readable"
# Or, without host tools:
docker run --rm -i postgres:16-alpine pg_restore --list < /var/backups/velo/pre-upgrade-$TS.dump > /dev/null
```

**Isolated restore drill.** It uses a throwaway container with no network and a throwaway password, and leaves nothing behind.
```bash
docker run -d --name velo-restore-drill --network none -e POSTGRES_PASSWORD=drill postgres:16-alpine
sleep 5
docker exec -i velo-restore-drill pg_restore -U postgres -d postgres --create --no-owner < /var/backups/velo/pre-upgrade-$TS.dump
for t in users wallets wallet_transactions rides vehicles docks dock_slots refresh_tokens; do
  printf '%s live=%s restored=%s\n' "$t" \
    "$($C exec -T postgres psql -U velo -d velo -Atc "select count(*) from $t")" \
    "$(docker exec velo-restore-drill psql -U postgres -d velo -Atc "select count(*) from $t")"
done
docker rm -f velo-restore-drill
```
Every `live` count must equal its `restored` count. Record the output and the dump's SHA-256 (`sha256sum`). Copy the dump off the instance, for example to OCI Object Storage, before migrating.

## 9. Day-to-day operations

| Task | Command |
|---|---|
| Status | `$C ps` |
| Logs | `$C logs -f backend` (rotated at 10 MB × 5 files per container) |
| Maintenance on / off | `$C exec caddy touch /etc/caddy/maintenance/enabled` / `$C exec caddy rm /etc/caddy/maintenance/enabled` |
| Restart after a secret change | `$C up -d --force-recreate backend` |
| Upgrade | Follow section 6. Never `up -d` a new image over a running one without the cutover steps if the release contains migrations. |

The Postgres password is applied only when the data volume is first initialised. To change it later, follow `docs/runbooks/secret-rotation.md` §3.

## 10. Not verified by the change that added this document
- **Only `docker compose config` was run**, on the developer machine and in CI. It validates the compose file but nothing else.
- **Not yet done:** an image build, a container start, Caddy's own Caddyfile validation (`caddy validate`) and a TLS issuance. All of these need a running Docker engine or the real host, and must be done during the first deployment.
- **The firewall and nmap evidence** above exist only once an operator captures them on the real instance.

## 11. First production admin (one time)
A new database has no admin, and the API cannot create the first one: `PATCH /admin/users/{id}/role` itself requires an admin. The first admin is therefore promoted with one controlled, audited database transaction. Promote every later admin through `PATCH /api/v1/admin/users/{id}/role`, which writes the `ADMIN_SET_USER_ROLE` audit row. Never use SQL for later admins.

**Prerequisites:**
- The person signs in to the Velo app once with their own phone number. The first `POST /auth/login` with a valid Firebase ID token creates their `users` row with `role = USER`. On a new database this needs traffic to be open (§5). For a cutover, use a user who already exists.
- From the Firebase console (*Authentication → Users*), note the person's **User UID** and **phone number** in E.164 format (for example `+919800000000`). Both must match the same row, so a typo cannot promote the wrong person.
- A change reference (ticket or checklist entry) and the operator's name, for the audit row.

**Procedure.** Run the transaction in an interactive `psql` session, so you can read each result before committing:
```bash
$C exec postgres psql -U velo -d velo \
  -v uid='<firebase UID>' -v phone='<+E.164 phone>' \
  -v meta='first production admin; operator=<name>; ref=<ticket>'
```
```sql
\set ON_ERROR_STOP on
BEGIN;

-- 1. Exactly one active USER row must match. Stop (ROLLBACK) on anything else.
SELECT id, phone_number, role, is_active, created_at
FROM users WHERE firebase_uid = :'uid' AND phone_number = :'phone';

-- 2. This procedure is only for the FIRST admin. It must return 0.
SELECT count(*) AS existing_admins FROM users WHERE role = 'ADMIN';

-- 3. Promote and audit in one statement. It does nothing unless step 2 holds.
WITH promoted AS (
    UPDATE users
       SET role = 'ADMIN', updated_at = (now() AT TIME ZONE 'UTC')
     WHERE firebase_uid = :'uid' AND phone_number = :'phone'
       AND role = 'USER' AND is_active
       AND NOT EXISTS (SELECT 1 FROM users WHERE role = 'ADMIN')
    RETURNING id
)
INSERT INTO audit_logs (user_id, action, resource_type, resource_id, meta)
SELECT id, 'ADMIN_BOOTSTRAP_PROMOTED', 'user', id::text, :'meta' FROM promoted
RETURNING user_id;

-- 4. It must return exactly one row: the id from step 1.
SELECT id, phone_number, role FROM users WHERE role = 'ADMIN';
```
- If step 3 returned **exactly one** `user_id`, and step 4 shows **exactly one** admin with that id, run `COMMIT;`.
- Otherwise run `ROLLBACK;` and investigate. Never rerun with relaxed conditions.

**After the commit:**
- The admin role takes effect on the next request: every admin route re-reads `users.role` from the database. The `role` claim in tokens issued earlier still says `USER` until they expire, so the admin should sign out and in again for the app to show it.
- Record the user id, the audit row and the operator in `docs/release/stage1-checklist.md`. Check the audit row:
  ```bash
  $C exec -T postgres psql -U velo -d velo -c \
    "SELECT user_id, action, meta, created_at FROM audit_logs WHERE action = 'ADMIN_BOOTSTRAP_PROMOTED';"
  ```
- To revoke the admin later, use `PATCH /api/v1/admin/users/{id}/role` with `{"role": "USER"}` from another admin account.

## 12. Demo docks, demo inventory and dock-pair fares (one time)
Stage 1 offers only simulated rides at demo docks. A demo ride needs all of the following:
- an active **demo origin dock** holding a **demo vehicle** that is `AVAILABLE`, with battery at or above `VEHICLE_BATTERY_MIN_THRESHOLD` (20 %);
- a **demo destination dock** with a free slot;
- an **active fare for that ordered dock pair**. Fares are directional, so A→B and B→A are separate rows;
- `DOCK_SIMULATOR_ENABLED=true`;
- a rider listed in `DEMO_USER_ALLOWLIST`, with enough SIMULATED credit (at least `WALLET_MIN_RIDE_BALANCE` and the fare).

Everything below goes through the admin API, so the normal validation and audit apply:
- class checks: demo vehicles only in demo docks;
- slot creation;
- the duplicate-fare check;
- `DOCK_FARE_CREATED` audit rows.

Nothing is written to the database directly.

**1. Enable the simulator and the demo allowlist.** Set these in `/etc/velo/compose.env`, then recreate the backend with `$C up -d --force-recreate backend`:
```bash
DOCK_SIMULATOR_ENABLED=true
DEMO_USER_ALLOWLIST=<demo user UUIDs and/or E.164 phones, comma-separated>
```

**2. Create the docks, vehicles and fares.** The script below runs inside the running backend container and calls the API on `localhost:8000`, so it works while maintenance is on.

It authenticates as the §11 admin with a short-lived access token, signed in memory by the backend's own `JWTService`. This adds no new power: anyone who can run `docker compose exec` here can already read the signing key. The token is still an admin credential, so the script never prints or stores it, and it expires after `ACCESS_TOKEN_EXPIRE_MINUTES` (15 minutes).

Before writing anything, the script checks two things and stops if either fails:
- the token must be accepted as ADMIN, which shows that the §11 promotion worked;
- no dock may already have one of the given names.

Set the variables to the real demo site. Keep the number of vehicles per dock below the number of slots, so every dock has a free slot to end a ride in.
```bash
$C exec -T \
  -e ADMIN_USER_ID='<admin user id from §11>' \
  -e DOCK_A_NAME='Velo Demo Dock A' -e DOCK_A_LAT='<lat>' -e DOCK_A_LNG='<lng>' -e DOCK_A_ADDRESS='<address>' \
  -e DOCK_B_NAME='Velo Demo Dock B' -e DOCK_B_LAT='<lat>' -e DOCK_B_LNG='<lng>' -e DOCK_B_ADDRESS='<address>' \
  -e SLOTS_PER_DOCK=4 -e VEHICLES_PER_DOCK=2 -e QR_PREFIX='DEMO' -e FARE_INR='25.00' \
  backend python - <<'PY'
import os
import uuid

import httpx

from app.core.jwt import JWTService

env = os.environ
admin_id = uuid.UUID(env["ADMIN_USER_ID"])
slots, per_dock = int(env["SLOTS_PER_DOCK"]), int(env["VEHICLES_PER_DOCK"])
if not 0 < per_dock < slots:
    raise SystemExit("VEHICLES_PER_DOCK must be at least 1 and below SLOTS_PER_DOCK")

token = JWTService().create_access_token(admin_id, "ADMIN")  # in memory only, never printed
api = httpx.Client(base_url="http://localhost:8000/api/v1",
                   headers={"Authorization": f"Bearer {token}"}, timeout=15)


def call(method, path, body=None):
    r = api.request(method, path, json=body)
    if r.status_code >= 300:
        raise SystemExit(f"FAILED {method} {path}: {r.status_code} {r.text}")
    return r.json()["data"]


call("GET", "/admin/dock-fares?limit=1")  # 401/403 here: the §11 promotion is missing
specs = [
    {"name": env[f"DOCK_{k}_NAME"], "location_lat": float(env[f"DOCK_{k}_LAT"]),
     "location_lng": float(env[f"DOCK_{k}_LNG"]), "address": env[f"DOCK_{k}_ADDRESS"],
     "total_slots": slots, "is_demo": True}
    for k in ("A", "B")
]
existing = {d["name"] for d in call("GET", "/docks?active_only=false")}
if clash := [s["name"] for s in specs if s["name"] in existing]:
    raise SystemExit(f"Refusing: docks already exist: {clash}. Nothing was written.")

docks = []
for label, spec in zip("AB", specs):
    dock = call("POST", "/docks", spec)
    free = sorted(call("GET", f"/docks/{dock['id']}")["slots"], key=lambda s: s["slot_number"])
    for i, slot in enumerate(free[:per_dock], start=1):
        v = call("POST", "/docks/vehicles", {
            "qr_code": f"{env['QR_PREFIX']}-{label}-{i:02d}", "battery_level": 100,
            "slot_id": slot["id"], "is_demo": True,
        })
        print(f"vehicle {v['qr_code']} {v['id']} dock {label} slot {slot['slot_number']}")
    docks.append(dock)
    print(f"dock {label} {dock['id']} {dock['name']} is_demo={dock['is_demo']}")

a, b = docks
for origin, dest in ((a, b), (b, a)):
    fare = call("POST", "/admin/dock-fares", {
        "origin_dock_id": origin["id"], "destination_dock_id": dest["id"],
        "amount": env["FARE_INR"], "currency": "INR", "is_active": True,
    })
    print(f"fare {fare['id']} {origin['name']} -> {dest['name']} {fare['amount']} {fare['currency']}")
print("demo bootstrap complete")
PY
```
Each API call commits on its own. If the script stops part-way, read its output, then finish the missing items with the same endpoints, or deactivate what it created (`PATCH /docks/{id}` with `{"is_active": false}`). Never delete rows by hand. Rerunning it with the same dock names is refused.

**3. Verify** and record the ids printed by the script in the checklist:
```bash
$C exec -T postgres psql -U velo -d velo -c "
  SELECT d.name, d.is_demo, d.is_active, d.total_slots,
         count(v.id) FILTER (WHERE v.is_demo AND v.status = 'AVAILABLE') AS demo_vehicles
  FROM docks d LEFT JOIN dock_slots s ON s.dock_id = d.id LEFT JOIN vehicles v ON v.slot_id = s.id
  GROUP BY d.id ORDER BY d.name;"
$C exec -T postgres psql -U velo -d velo -c "
  SELECT o.name AS origin, t.name AS destination, f.amount, f.currency, f.is_active
  FROM dock_pair_fares f JOIN docks o ON o.id = f.origin_dock_id JOIN docks t ON t.id = f.destination_dock_id;"
$S python scripts/audit_invariants.py          # all checks ok
```
Then run the checklist's smoke test (§6) as an allowlisted demo user:
1. a simulated top-up;
2. a token at dock A, which must show `unlock_mode = SIMULATED`;
3. simulate-unlock;
4. end at dock B;
5. check that only SIMULATED funds were debited.

## 13. Ledger source `LEGACY_TOPUP` (migration deviation)
Migration `20261212_0002` departs from the original Stage 1 plan in one place. Operators reading wallet data need to know about it. The decision record is ADR-004 §8.

**What it does:**
- **Historical top-ups stay SIMULATED.** Every `wallet_transactions` row that existed before the upgrade with `source = 'TOPUP'` becomes `fund_type = 'SIMULATED'`, like all legacy money, and is relabelled `source = 'LEGACY_TOPUP'`. Its amount, balance and reference are not changed.
- **New `TOPUP` rows are REAL.** From Stage 1 on, `source = 'TOPUP'` means a verified real-money top-up only. The database enforces this with `ck_wallet_txn_topup_fund` (TOPUP → REAL) and `ck_wallet_txn_legacy_topup_fund` (LEGACY_TOPUP → SIMULATED). In Stage 1 no `TOPUP` row can be written at all, because real payments are refused.
- **The original label is preserved.** The pre-upgrade rows, including `source = 'TOPUP'`, are kept unchanged in the backup table `legacy_backup_wallet_transactions_<UTC timestamp>`, created by the same migration. The backup tables are never altered or dropped by Stage 1. Do not modify them: they are the evidence for reconciliation and audit.

**Check it after the upgrade.** Fill in the backup table name, which the migration prints as `backup legacy_backup_wallet_transactions_<ts>: <rows> rows`:
```sql
-- Equals the "<n>" printed by the migration.
SELECT count(*) FROM wallet_transactions WHERE source = 'LEGACY_TOPUP';
-- The same rows, still labelled TOPUP in the backup.
SELECT count(*) FROM "legacy_backup_wallet_transactions_<ts>" WHERE source = 'TOPUP';
-- Both must be 0.
SELECT count(*) FROM wallet_transactions WHERE source = 'TOPUP';
SELECT count(*) FROM wallet_transactions WHERE source = 'LEGACY_TOPUP' AND fund_type <> 'SIMULATED';
```
The first two counts must be equal. Record all four values in the checklist.
