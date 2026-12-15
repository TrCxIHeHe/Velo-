# Runbook: rotating backend secrets

**Audience:** the operator deploying or maintaining the Velo backend.
**Related:** `docs/deployment/production.md` (host setup, `$C`), `docs/deployment/environment.md` (variables and rules), `backend/docker/docker-compose.prod.yml`.

## How production reads secrets
This runbook matches `backend/docker/docker-compose.prod.yml`, the only supported production setup.

- **Each secret is one file under `/etc/velo` on the host**, named exactly as in the table below. Compose mounts each file read-only into the container at `/run/secrets/<secret name>`.
- **The backend loads them automatically.** The compose file sets `SETTINGS_SECRETS_DIR=/run/secrets`, so the file `/run/secrets/jwt_private_key` supplies the setting `JWT_PRIVATE_KEY`, and so on. Do **not** set `JWT_PRIVATE_KEY_FILE`, `JWT_PUBLIC_KEY_FILE`, `RIDE_TOKEN_SECRET`, `DATABASE_URL` or `REDIS_URL` anywhere else, including the env file. The backend refuses to start if a key is configured both inline and as `*_FILE`.
- **Permissions:**
  - Each secret file is `0444`. Compose bind-mounts the host file with its host permissions, and the containers read it as non-root users (`appuser`, `postgres`, `redis`).
  - Protection on the host comes from the directory: `/etc/velo` is owned by root with mode `0700`, so no other host user can open the files.
  - Do not use `0400`: the non-root container users could not read the files, and the backend would fail to start.
- **Non-secret settings**, including `JWT_KEY_ID`, live in `/etc/velo/compose.env` (mode `0600`).
- **A changed secret is picked up only when the container is recreated:** `$C up -d --force-recreate <service>`. A restart is not enough when the file was replaced, because the running container still holds the old file.

| Host file (`/etc/velo/…`) | In the container | Setting it supplies | Used by |
|---|---|---|---|
| `jwt_private_key` | `/run/secrets/jwt_private_key` | `JWT_PRIVATE_KEY` | backend |
| `jwt_public_key` | `/run/secrets/jwt_public_key` | `JWT_PUBLIC_KEY` | backend |
| `ride_token_secret` | `/run/secrets/ride_token_secret` | `RIDE_TOKEN_SECRET` | backend |
| `database_url` | `/run/secrets/database_url` | `DATABASE_URL` | backend |
| `redis_url` | `/run/secrets/redis_url` | `REDIS_URL` | backend |
| `firebase_service_account.json` | `/run/secrets/firebase_service_account` | read from `FIREBASE_SERVICE_ACCOUNT_PATH`, which the compose file fixes to that path | backend |
| `postgres_password` | `/run/secrets/postgres_password` | `POSTGRES_PASSWORD_FILE` (used only when the data volume is first initialised) | postgres |
| `redis_password` | `/run/secrets/redis_password` | `requirepass` | redis |

All commands below run on the host from `/opt/velo/backend/docker`, with `$C` defined as in `docs/deployment/production.md` §4 step 5:
```bash
C="docker compose --env-file /etc/velo/compose.env -f docker-compose.prod.yml"
```

**Safe file replacement.** Write each new value to a `.new` file in `/etc/velo`, then `mv` it over the old one, so a service never reads a half-written file:
```bash
sudo -s
umask 077 && cd /etc/velo
# … create <name>.new …
chmod 0444 <name>.new && mv <name>.new <name>
exit
```

## Background: compromised material
Two items were committed to this repository's history. They must be treated as **public**:

- **The development RSA key pair.** It was the default `JWT_PRIVATE_KEY` and `JWT_PUBLIC_KEY` in `backend/app/config.py` before Stage 1.
- **The ride-token secret `dev_ride_secret_change_before_deploy`.**

Stage 1 removes both from the source. The history is not rewritten, so the key text remains in old commits, and the Gitleaks full-history report flags it.

**Rules:**
- Never configure either item in any environment.
- Every environment that ever ran with them, including any shared dev or staging server, must rotate. See the procedures below.
- The startup validator refuses the known ride secret in staging and production.
- The old JWT key is rejected by construction. Every token must carry the configured `kid`, and must verify against the configured public key.

Record each rotation (date, environment, new `JWT_KEY_ID`, operator) in `docs/release/stage1-checklist.md`. Do not record anything as rotated until it actually has been.

---

## 1. JWT signing key (access tokens)
**Effect:** every access token in circulation becomes invalid at once, and clients get 401. The runbook also revokes refresh tokens, so every user logs in again. Plan the rotation for a maintenance window.

1. **Maintenance on:** `$C exec caddy touch /etc/caddy/maintenance/enabled`.
2. **Generate a new key pair on the host**, as root, straight into `/etc/velo`. The private key never leaves the host. Never reuse the old pair.
   ```bash
   sudo -s
   umask 077 && cd /etc/velo
   openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out jwt_private_key.new
   openssl rsa -in jwt_private_key.new -pubout -out jwt_public_key.new
   chmod 0444 jwt_private_key.new jwt_public_key.new
   mv jwt_private_key.new jwt_private_key
   mv jwt_public_key.new jwt_public_key
   ls -l /etc/velo/jwt_private_key /etc/velo/jwt_public_key   # -r--r--r-- root root
   stat -c '%a %U' /etc/velo                                   # 700 root
   exit
   ```
   The names must be exactly `jwt_private_key` and `jwt_public_key`: the compose file mounts those names, and nothing else.
3. **Set a new key id.** In `/etc/velo/compose.env`, set `JWT_KEY_ID` to a value never used before, for example `2026-12-k2`. Do not add `JWT_PRIVATE_KEY`, `JWT_PUBLIC_KEY` or any `*_FILE` variable: the keys reach the backend only through `/run/secrets`.
4. **Revoke all refresh tokens** in the same window, so no session survives the rotation:
   ```bash
   $C exec -T postgres psql -U velo -d velo -c \
     "UPDATE refresh_tokens SET revoked = true WHERE revoked = false;"
   ```
5. **Recreate the backend:** `$C up -d --force-recreate backend`. Startup fails closed if the keys are missing, unreadable, malformed, mismatched or shorter than 2048 bits, or if `JWT_KEY_ID` is empty. If it fails, `$C logs backend` names the setting, never its value.
6. **Verify while maintenance is still on:**
   - `$C logs backend | grep "starting up"` shows the new `jwt_key_id`.
   - `$C exec backend curl -fsS http://localhost:8000/api/v1/health` succeeds.
   - A token issued before the rotation returns 401 `AUTH_INVALID_TOKEN`.
7. **Maintenance off:** `$C exec caddy rm /etc/caddy/maintenance/enabled`. Confirm that a fresh login succeeds.
8. **Destroy every copy of the old private key** outside `/etc/velo`, including laptops, CI variables, old `.env` files and backups of `/etc/velo` taken before the rotation.

There is no dual-key acceptance window. Only the one configured key is accepted.

## 2. Ride-token secret
**Effect:** legacy ride JWTs (`ride_token` values without the `rt2_` prefix) signed with the old secret are rejected. Current opaque `rt2_` tokens are unaffected, because they are looked up by digest. In Stage 1, `/rides/confirm` is disabled anyway (`HARDWARE_ENABLED=false`).

1. Generate the new secret on the host into `/etc/velo/ride_token_secret`, using the safe replacement above:
   ```bash
   sudo -s
   umask 077 && cd /etc/velo
   python3 -c 'import secrets; print(secrets.token_urlsafe(48), end="")' > ride_token_secret.new
   chmod 0444 ride_token_secret.new && mv ride_token_secret.new ride_token_secret
   exit
   ```
   The backend reads it as `RIDE_TOKEN_SECRET` through `SETTINGS_SECRETS_DIR`. Do not set `RIDE_TOKEN_SECRET` in the env file.
2. Recreate the backend: `$C up -d --force-recreate backend`. Startup fails in staging and production if the secret is shorter than 32 bytes or is a known development value.
3. Verify that a ride token signed with the old secret returns 401 `RIDE_TOKEN_INVALID`. The test `backend/tests/core/test_ride_token_secret.py` covers this.

## 3. Database and Redis credentials
Use hex passwords (`openssl rand -hex 32`): they need no URL encoding or config escaping. Plan a short maintenance window, since the backend is recreated.

**PostgreSQL.** `postgres_password` is applied only when the data volume is first initialised, so changing the file alone does nothing. Change the role's password first, then the files:
```bash
sudo -s
umask 077 && cd /etc/velo
PG=$(openssl rand -hex 32)
cd /opt/velo/backend/docker
# Fed through stdin, so the password never appears in process arguments.
printf "ALTER ROLE velo PASSWORD '%s';\n" "$PG" | \
  docker compose --env-file /etc/velo/compose.env -f docker-compose.prod.yml \
  exec -T postgres psql -U velo -d velo -v ON_ERROR_STOP=1
cd /etc/velo
printf '%s' "$PG" > postgres_password.new
printf 'postgresql+asyncpg://velo:%s@postgres:5432/velo' "$PG" > database_url.new
chmod 0444 postgres_password.new database_url.new
mv postgres_password.new postgres_password && mv database_url.new database_url
unset PG
exit
$C up -d --force-recreate backend
```
The backend's existing connections keep working until it is recreated; new connections need the new password. If `POSTGRES_USER` or `POSTGRES_DB` differ from `velo`, use the same values in the commands and in `database_url`.

**Redis.** Redis reads `redis_password` at start-up, so both containers are recreated together:
```bash
sudo -s
umask 077 && cd /etc/velo
RD=$(openssl rand -hex 32)
printf '%s' "$RD" > redis_password.new
printf 'redis://:%s@redis:6379/0' "$RD" > redis_url.new
chmod 0444 redis_password.new redis_url.new
mv redis_password.new redis_password && mv redis_url.new redis_url
unset RD
exit
$C up -d --force-recreate redis backend
```
Redis holds nothing persistent: ride-token replay keys and rate-limit counters are lost, which is safe, because the database is the correctness boundary.

**Verify** both with `$C ps` (all healthy) and `$C exec backend curl -fsS http://localhost:8000/api/v1/health`.

Staging and production refuse `postgres:postgres` and a Redis URL without credentials.

## 4. Firebase service account
1. In the Google Cloud console, create a new key for the service account.
2. Copy it to the host and install it as `/etc/velo/firebase_service_account.json`. The compose file mounts it at `/run/secrets/firebase_service_account`, which is the fixed `FIREBASE_SERVICE_ACCOUNT_PATH`.
   ```bash
   sudo install -m 0444 -o root -g root /path/to/new-key.json /etc/velo/firebase_service_account.json.new
   sudo mv /etc/velo/firebase_service_account.json.new /etc/velo/firebase_service_account.json
   shred -u /path/to/new-key.json
   ```
3. Recreate the backend: `$C up -d --force-recreate backend`.
4. Verify that login works, then delete the old key in the console.

## 5. Razorpay secrets
Not applicable to Stage 1: `PAYMENTS_PROVIDER=razorpay` is refused. When real payments are enabled in a later stage, rotate the secrets in the Razorpay dashboard and update `RAZORPAY_KEY_SECRET` and `RAZORPAY_WEBHOOK_SECRET` together.

## Local development
- **No action is needed for a fresh checkout.** Leave the JWT keys and `RIDE_TOKEN_SECRET` unset, and development gets ephemeral values.
- **If your local `backend/.env` contains a JWT key pair,** make sure it is not the historically committed one. If in doubt, delete those lines.
- **Tests** generate their own key pair and ride secret per session, in `backend/tests/conftest.py`, and never use the keys or ride secret from your `.env`.
