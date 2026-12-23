# Stage 1, step 11 report: release validation (S-H14)

**Plan step:** `verify_stage1_config.py`; API, domain and ADR docs; the release checklist; the deferred list; the final report.
**Gate:** full suite compared with the baseline. **Met** (see [stage1-final-report.md](stage1-final-report.md)).

## What was done, and how

### [scripts/verify_stage1_config.py](../../backend/scripts/verify_stage1_config.py)
- Loads the real settings: environment, `.env` and the secrets directory. A configuration the validator refuses prints `FAIL configuration refused by the validator: …` and exits 1. Importing `app.config` is guarded, so it fails cleanly instead of with a traceback.
- Then checks, without ever printing secret values:
  - production environment and stage 1;
  - payments simulated (or disabled) and hardware off;
  - no implemented real-capability prerequisites; `hardware_ready()` and `real_payments_ready()` both false;
  - a real JWT key ID (not `dev` or `ephemeral-dev`);
  - the ride-token secret is not a known value;
  - CORS lists exact origins;
  - simulator and allowlist consistency (a warning only);
  - optionally `--check-db`: the migration head is `20261212_0003`.
- **Plan verification item 5, run on the command line:**
  - `ENVIRONMENT=production` with development defaults → `NOT READY`, exit 1.
  - With generated test secrets, supplied through `SETTINGS_SECRETS_DIR` exactly as the production compose does, and `--check-db` against the PostgreSQL container → **all 12 checks `ok`, `READY`, exit 0**.
- **Tests:** [test_verify_stage1_config.py](../../backend/tests/core/test_verify_stage1_config.py), 3 tests:
  - a complete configuration passes;
  - development values fail;
  - the CLI refuses production on development defaults, without a traceback.

### End-to-end development smoke test (plan verification item 4)
A one-off script, kept in the session scratch area and not committed, drove the **real app in-process against PostgreSQL 16** at migration head `20261212_0003`. It used a mocked Firebase verifier and in-memory Redis.

**12/12 checks passed:**
1. The admin places a demo vehicle at a demo dock.
2. The admin configures the A→B fare.
3. `POST /wallet/topup` returns **410**.
4. A simulated order confirmed **twice** gives **one** credit.
5. A demo-dock token has **`unlock_mode = SIMULATED`**.
6. `POST /rides/confirm` returns **503** with hardware off.
7. `simulate-unlock` gives ACTIVE with `activation_source = SIMULATED`.
8. Ending the ride gives COMPLETED with `fare_paise = 2000`.
9. The fare is debited **from SIMULATED only**: real 0, simulated 8000.
10. Revenue excludes simulated money.
11. `audit_invariants.py` reports no findings.
12. The reconciliation report shows 0 fund mismatches.

### Documentation
- **API:**
  - [docs/api/wallet.md](../api/wallet.md): split balances, transaction fields, the 410 top-up, admin adjust;
  - [payments.md](../api/payments.md): simulated orders, the cap, idempotent confirm, Razorpay disabled;
  - [rides.md](../api/rides.md): `unlock_mode`, simulate-unlock, the hardware 503 gate, the end-dock class rules, fund mapping, quote fields;
  - [admin.md](../api/admin.md): `is_demo`, reclassification, the revenue split, canonical fleet stats.
- **Domain:**
  - [ride_state_machine.md](../domain/ride_state_machine.md) and [vehicle_state_machine.md](../domain/vehicle_state_machine.md) each gain a **"Stage 1: as implemented (authoritative)"** section: the real states and transitions, activation sources, CHECK constraints, canonical slots and the mirror, inventory classes.
  - [wallet_funds.md](../domain/wallet_funds.md) was written in steps 4 and 7.
- **ADR:** [ADR-004](../decisions/ADR-004-stage1-simulation-and-funds.md), written in steps 5 and 6.
- **Release:**
  - [stage1-checklist.md](stage1-checklist.md): release identity (SHA, image digest, Flutter build, migration head), required flags, secret evidence, network and `nmap` evidence, the 8 cutover steps with dump, restore drill and reconciliation sign-off, the smoke list, rollback, approvals;
  - [stage1-deferred.md](stage1-deferred.md): the Stage 2 funding decision, the HW and PAY items, the contract migration, dependency advisories, ops and verification gaps.

### Test hardening during the final run
The first full PostgreSQL run after step 11 had **1 failure out of 62**. Four following full runs passed 62/62, so it could not be reproduced. The likeliest cause:
- `test_existing_backup_name_aborts_instead_of_overwriting` pre-created backup tables for only an 8-second window.
- On a heavily loaded run (that one was the slowest), the migration could reach its backup step after the window.

The window is now 120 seconds. **The root cause is not confirmed.** Watch the CI PostgreSQL job.

The CI ruff ratchet also caught a new finding in this step's own test (`subprocess.run` without `check=`), which was fixed. That is the ratchet working as intended.

## Deviations
1. **The smoke-test script is not committed.** It was a verification tool, run once. The checklist's §6 repeats the same steps for production.
2. **The state-machine docs were not rewritten.** They describe a richer target design (REQUESTED, ASSIGNED, RESERVED and so on). A clearly labelled "as implemented" section was added at the top instead of deleting the target design.
