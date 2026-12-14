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

For Stage 1, the release migration revision is `20261212_0003` once those migrations exist (plan steps 3 and 7). Run `scripts/verify_stage1_config.py` (plan step 11) inside the backend container before opening traffic.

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
5. **Migrate** to the explicit target: `$C run --rm backend alembic upgrade 20261212_0003`.
6. **Reconcile:** run `scripts/money_reconciliation_report.py` (plan step 3) and get sign-off on its output.
7. **Deploy and validate while maintenance is still on:** `$C up -d backend`, then:
   - `verify_stage1_config.py`;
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
