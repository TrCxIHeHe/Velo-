# Velo Stage 1: final report (S-H01 to S-H14)

**Audience:** the release owner and the engineers reviewing the Stage 1 change.
**Branch:** `feature/dock-vision`. Steps 0–2 are committed as `44f661c`; **steps 3–11 are uncommitted** in the working tree. Nothing has been pushed.
**Per-step detail and deviations:** `stage1-step03-report.md` to `stage1-step11-report.md`. Steps 0–2 were reported in the conversation, with their baseline in `stage1-baseline.md`.

## Final verification compared with the baseline

| Check | Baseline (step 0, `f875273`) | Final |
|---|---|---|
| Backend tests (SQLite) | 210 passed | **419 passed**, 62 skipped (the PostgreSQL tests, which need `TEST_DATABASE_URL`) |
| Backend tests (PostgreSQL 16, `-m postgres`) | none existed | **62 passed** in 4 consecutive full runs. One earlier full run had 1 intermittent failure, probably the backup-name timing window, since widened (see the step 11 report). |
| Ruff (`app tests`) | 120 findings, non-blocking | **85**, with a **blocking per-rule ratchet** in CI |
| `flutter analyze` | 10 issues (8 `print`s, one of which printed the access token) | **No issues found**; `avoid_print` is an error |
| `flutter test` | 52 passed | **78 passed** |
| Migration head | `20261013_0001` | **`20261212_0003`** (expand only) |
| End-to-end smoke test (PostgreSQL, real app) | — | **12/12** |
| `verify_stage1_config.py` | — | Development defaults → NOT READY; Stage 1 secrets → **READY** |
| `actionlint` | — | 0 problems |
| Gitleaks, new commits | — | no leaks |

## The 11 deliverables

| # | Deliverable (plan step) | Status | Where |
|---|---|---|---|
| 0 | Baseline recorded | Done | `stage1-baseline.md` |
| 1 | Config and secrets: fail-closed validator, `SecretStr`, JWT `kid`, ride secret, capability gates, hardware gate before the body is read, error envelope (S-H01, 02, 03, 09 gate) | Done | step 0–2 commit; `environment.md`, `secret-rotation.md` |
| 2 | Production deployment profile: Caddy-only ports, internal data network, file secrets (S-H04) | Done (config-validated only) | `docker-compose.prod.yml`, `Caddyfile`, `production.md` |
| 3 | Money schema: `payment_orders`, paise, isolated funds, `is_demo`, `activation_source`, backups, opening balances, reconciliation report (S-H05/06) | Done | `stage1-step03-report.md` |
| 4 | Wallet fund API, simulated payments, topup 410, Razorpay behind the REAL gate, admin `fund_type`, revenue split, guarded scripts (S-H05/06) | Done | `stage1-step04-report.md` |
| 5 | Rides: lock order, unlock modes, simulate-unlock, fund mapping, class rules, Redis as a filter only, post-commit notifications, errors propagate (S-H07/08/09) | Done | `stage1-step05-report.md`, ADR-004 |
| 6 | Atomic refresh rotation, device rules, grace window (S-H10) | Done | `stage1-step06-report.md` |
| 7 | Invariants migration (15 CHECKs plus UNIQUE), slot helpers, inventory classes and reclassification, `audit_invariants.py` (S-H11) | Done | `stage1-step07-report.md` |
| 8 | Flutter: token `print` removed, redacting logger, single-flight refresh (S-H12, S-H10 client) | Done | `stage1-step08-report.md` |
| 9 | Flutter: paise models, split balances, simulated top-up, demo badges, simulate-unlock UI | Done (no device run) | `stage1-step09-report.md` |
| 10 | CI: PostgreSQL job, migration jobs, ruff ratchet, Flutter, compose check, gitleaks (blocking diff plus history report), pip-audit, pinned SHAs (S-H13) | Done (not yet run on GitHub) | `stage1-step10-report.md` |
| 11 | Release validation: verify script, API/domain/ADR docs, checklist, deferred list (S-H14) | Done | `stage1-step11-report.md` |

## Deviations that need attention
1. **New ledger source `LEGACY_TOPUP`** (step 7). **Approved by the project owner on 2026-12-15**; recorded in ADR-004 §8.
   - The plan's decision 6 (all legacy money becomes SIMULATED, including legacy `TOPUP` rows) contradicts its own CHECK `TOPUP → REAL`. `_0003` would always abort on real data.
   - Resolution: `_0002` relabels legacy `TOPUP` rows as `LEGACY_TOPUP`, which is SIMULATED-only and has its own CHECK. Neither rule is weakened, and the original source is kept in the backup tables.
2. **The Stage 2 funding gap is still open.** HARDWARE rides can only be paid from REAL, which stays 0 until Stage 3. A decision is needed before any hardware is enabled; `stage1-deferred.md` has the details.
3. **Lint blocks through a ratchet** rather than a full clean: 85 findings remain, and new ones are blocked.
4. **One gitleaks content allowlist** covers a non-secret placeholder already committed in `44f661c`. There is no fingerprint suppression.
5. **pip-audit advisories** against `pillow`, `pyasn1`, `starlette`, `orjson`, `python-jose` and `ecdsa` are reported, not fixed (step 10 and the deferred list).

## Not done, or not verified (nothing below is claimed)
- No GitHub Actions run, because nothing is pushed.
- No production image build or container start; no `caddy validate`; no TLS issuance.
- No live infrastructure was touched. **No secret has been rotated.** No `pg_dump` or restore drill has been run against real data. No reconciliation has been signed off. The release checklist is intentionally blank.
- No Flutter device or emulator run.
- No migration rehearsal on a copy of production data.

## Local environment left running
- I started **Docker Desktop**, and a throwaway container **`velo-stage1-pg`** (`postgres:16-alpine`, bound to `127.0.0.1:55432`, test-only password) holds disposable test data.
- To remove it: `docker rm -f velo-stage1-pg`.
- Temporary files from this session are in the session scratch area, not in the repository.
