# Stage 1 release checklist

**Audience:** the release owner and the operator performing the cutover.
**How to use:** fill every `____` with the real value or evidence on release day. Nothing in this file is filled in by the change that created it. Do not mark an item done unless it was actually done.

Procedures: [production.md](../deployment/production.md) · Variables: [environment.md](../deployment/environment.md) · Secrets: [secret-rotation.md](../runbooks/secret-rotation.md) · Decisions: [ADR-004](../decisions/ADR-004-stage1-simulation-and-funds.md) · Deferred: [stage1-deferred.md](stage1-deferred.md)

## 1. Release identity

| Item | Value |
|---|---|
| Git commit SHA (release) | `____` |
| Backend image tag (`VELO_IMAGE_TAG`) | `____` (must equal the SHA) |
| Backend image digest (`docker image inspect … --format '{{.Id}}'`) | `____` |
| Flutter build (version, build number, artifact SHA-256) | `____` |
| Migration head applied | must be **`20261212_0003`**: `____` |
| CI run URL (all blocking jobs green) | `____` |

## 2. Flags (from `/etc/velo/compose.env` and the startup log)

| Flag | Required value | Observed |
|---|---|---|
| `ENVIRONMENT` | `production` | `____` |
| `RELEASE_STAGE` | `1` | `____` |
| `PAYMENTS_PROVIDER` | `simulated` | `____` |
| `HARDWARE_ENABLED` | `false` | `____` |
| `DOCK_SIMULATOR_ENABLED` | `true` only if demo rides are offered | `____` |
| `DEMO_USER_ALLOWLIST` | the agreed demo users (count) | `____` |
| `JWT_KEY_ID` | a new rotation ID, never `dev` or `ephemeral-dev` | `____` |
| `CORS_ORIGINS` | exact origins | `____` |
| `python scripts/verify_stage1_config.py --check-db` | prints `READY` | paste output: `____` |

## 3. Secrets (see secret-rotation.md)
- [ ] The historical committed development key pair is **not** configured anywhere. A new key pair was generated on the host as `/etc/velo/jwt_private_key` and `/etc/velo/jwt_public_key` (secret-rotation.md §1). `JWT_KEY_ID`: `____`. Date: `____`
- [ ] `RIDE_TOKEN_SECRET` was generated fresh (≥ 32 bytes). Date: `____`
- [ ] Database and Redis passwords were generated (`openssl rand -hex 32`). Date: `____`
- [ ] Refresh tokens were revoked during the JWT rotation (`UPDATE refresh_tokens SET revoked = true …`). Row count: `____`
- [ ] `/etc/velo` is `0700 root`, the secret files are `0444`, and `compose.env` is `0600`. `ls -l` output: `____`
- [ ] Firebase client API keys are restricted in Google Cloud: Android package and SHA-1, iOS bundle, API allowlist. They appear in the gitleaks history report as `gcp-api-key`. Evidence: `____`

## 4. Network evidence (production.md §7)
- [ ] OCI NSG or security list allows only 80, 443 and 22 (admin IP). Screenshot or export: `____`
- [ ] `DOCKER-USER` rules are in place and survive a reboot. `iptables -L DOCKER-USER -n -v` output: `____`
- [ ] External `nmap -Pn -p- --open <ip>` shows only 80 and 443. Output: `____`
- [ ] `nmap -Pn -p 5432,6379,8000,8080 <ip>` shows all ports closed or filtered. Output: `____`
- [ ] `ss -tlnup` on the host shows only `docker-proxy` on 80 and 443, plus `sshd`. Output: `____`
- [ ] `/openapi.json`, `/docs` and `/redoc` return 404 through Caddy. Output: `____`

## 5. Cutover (production.md §6). In order, with no overlap of old and new instances.
- [ ] 1. Maintenance on (`/api/*` returns 503 `MAINTENANCE`). Time: `____`
- [ ] 2. All old writers stopped. `pg_stat_activity` shows no application sessions. Output: `____`
- [ ] 3. `pg_dump -Fc` taken. File: `____` SHA-256: `____`. `pg_restore --list` succeeded.
- [ ] 3b. Isolated restore drill: row counts equal for every table. Output: `____`
- [ ] 3c. Dump copied off the instance to: `____`
- [ ] 4. Data moved into the new stack, if migrating from the dev stack. Old stack and Adminer removed.
- [ ] 5. `alembic upgrade 20261212_0003` (explicit target). Migration output saved, including the printed backup table names `legacy_backup_*_<ts>`: `____`
- [ ] 5b. `LEGACY_TOPUP` check (production.md §13). Relabelled count printed by `_0002`: `____`. `LEGACY_TOPUP` rows: `____` (must equal it). Backup rows with `source = 'TOPUP'`: `____` (must equal it). `TOPUP` rows: `0`. Non-SIMULATED `LEGACY_TOPUP` rows: `0`.
- [ ] 6. `scripts/money_reconciliation_report.py`: `fund_mismatches = 0` and `latest_aggregate_mismatches = 0`. JSON/CSV stored at `____`. **Sign-off (name, date):** `____`
- [ ] 6b. `scripts/audit_invariants.py`: all checks `ok`. Output: `____`
- [ ] 7. New backend up. `verify_stage1_config.py --check-db` (run with `$S`, production.md §4 step 6) reports READY. Health check passed.
- [ ] 7a. First admin (production.md §11), only if none exists. User id: `____`. `ADMIN_BOOTSTRAP_PROMOTED` audit row present. Operator and ref: `____`
- [ ] 7b. Demo inventory (production.md §12). Dock A id: `____`. Dock B id: `____`. Demo vehicles per dock: `____`. Fare ids A→B / B→A: `____`. `DOCK_SIMULATOR_ENABLED=true`, and `DEMO_USER_ALLOWLIST` set. `audit_invariants.py` all `ok`.
- [ ] 7c. Allowlisted demo-user smoke test passed (§6 below).
- [ ] 8. Maintenance off. Time: `____`

## 6. Smoke test (allowlisted demo user, while maintenance is still on)
Reproduces the automated development smoke test from step 11; run it against production through `docker compose exec backend …`.
- [ ] `POST /wallet/topup` returns 410 `WALLET_TOPUP_DISABLED`.
- [ ] A simulated order is created and confirmed twice: one SIMULATED credit, `real_balance_paise = 0`.
- [ ] A demo-dock token has `unlock_mode = SIMULATED`.
- [ ] `simulate-unlock` gives ACTIVE with `activation_source = SIMULATED`.
- [ ] Ending at a demo dock debits SIMULATED only.
- [ ] `POST /rides/confirm` and `POST /docks/{id}/scan` return 503 `HARDWARE_DISABLED`.
- [ ] Admin revenue: `total_recharged = 0`, and simulated activity appears only in `simulated_credits`.
- [ ] Flutter release build on a device: the "DEMO CREDIT" banner, split balances, the Demo badges, and the "Start demo ride (simulated)" flow. Device and OS: `____`

## 7. Rollback (if needed)
Restore the step-3 dump into a fresh database volume, redeploy the previous image tag, and record the reason. **Never `alembic downgrade` in production.**
Rollback performed? `____`

## 8. Approvals

| Role | Name | Date |
|---|---|---|
| Release owner | `____` | `____` |
| Reconciliation sign-off | `____` | `____` |
| Operator (cutover) | `____` | `____` |
