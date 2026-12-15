# Stage 1, step 3 report: money schema (S-H05, S-H06 schema)

**Plan step:** migrations `20261212_0001` and `_0002` with their models (payment orders, funds, paise, `is_demo`, `activation_source`, backup, opening balance), `money.py`, reconciliation script.
**Gate:** fresh and upgrade migrations on PostgreSQL. **Met.**

## Results

| Check | Result |
|---|---|
| SQLite suite | **327 passed**, 10 skipped (the PostgreSQL tests, which skip without `TEST_DATABASE_URL`) |
| PostgreSQL suite (`pytest -m postgres`, PostgreSQL 16 in a local container) | **10 passed** |
| Money unit tests | 28 passed (part of the SQLite count) |
| Ruff | Step-3 files clean. Repo total 115 (step 2: 116; baseline: 120). |
| Migration head | `20261212_0002`. `_0003` arrives in step 7. |

**Local PostgreSQL.** I started Docker Desktop and ran a throwaway container, `velo-stage1-pg` (`postgres:16-alpine`). It listens on `127.0.0.1:55432` only, with the test-only password `velo_test_only`. It is still running and will serve the PostgreSQL tests of later steps.

To remove it: `docker rm -f velo-stage1-pg`.

## What was done, and how

### Migration `20261212_0001_payment_orders`
[20261212_0001_payment_orders.py](../../backend/alembic/versions/20261212_0001_payment_orders.py) creates `payment_orders` exactly as the plan specifies:
- `id`, and `user_id` (foreign key, indexed);
- `provider`, with a CHECK for SIMULATED or RAZORPAY;
- `amount_paise` BIGINT, with a CHECK that it is greater than 0;
- `currency`, and `status` with a CHECK for PENDING, CREDITED, EXPIRED or CANCELLED;
- `expires_at` and `credited_at`;
- `wallet_transaction_id`: a UNIQUE, nullable foreign key to the ledger. This is what makes "credit at most once" a database rule.
- `created_at` and `updated_at`;
- an index on `(user_id, created_at)`.

### Migration `20261212_0002_money_funds_inventory_expand` (additive)
[20261212_0002_money_funds_inventory_expand.py](../../backend/alembic/versions/20261212_0002_money_funds_inventory_expand.py) runs as **one transaction**: any failure rolls everything back, including the backups. It runs only on PostgreSQL.

1. **Pre-flight.** It checks everything first and lists every problem before aborting, never repairing anything. It aborts on:
   - a negative or NULL wallet balance;
   - existing `legacy-opening:` references, duplicate references, or ledger rows whose amount is NULL, ≤ 0, or **rounds to 0 paise**;
   - a NULL `balance_after`, or a ledger `type` other than CREDIT or DEBIT;
   - an ACTIVE or COMPLETED ride without `started_at`, or a PENDING ride with one;
   - an ACTIVE ride that has no vehicle, points to a missing vehicle, has a vehicle that is not `IN_RIDE` or is still in a slot, shares its vehicle with another open ride, has a missing start dock, or has no other active dock to end at.

   It also prints counts, including ACTIVE and PENDING rides.
2. **Backup.** It creates `legacy_backup_wallets_<UTC yyyymmddHHMMSS>` and `legacy_backup_wallet_transactions_<same>`.
   - If either name already exists, it aborts instead of overwriting.
   - It prints row counts.
   - Nothing ever drops these tables.
3. **New columns:**
   - `wallets`: `real_balance_paise` and `simulated_balance_paise`, both BIGINT NOT NULL DEFAULT 0;
   - ledger: `amount_paise`, `balance_after_paise` (the aggregate), `fund_balance_after_paise` and `fund_type`;
   - `rides`: `fare_paise` and `activation_source`;
   - `docks.is_demo` and `vehicles.is_demo`, both NOT NULL DEFAULT false.
4. **Backfill:**
   - Wallets: `simulated = ROUND(balance::numeric * 100)` and `real = 0`.
   - **Every ledger row is SIMULATED**, including `razorpay:*` references.
   - Rides: `fare_paise` is filled from `fare_amount`.
   - `activation_source = 'LEGACY'` for ACTIVE and COMPLETED rides, and for CANCELLED or EXPIRED rides that have `started_at`. It stays NULL otherwise.
5. **Opening balances.** One SQL statement compares each wallet's balance with its signed ledger sum. Where they differ by `diff`, it inserts:
   - a `LEGACY_OPENING_BALANCE` ledger row: SIMULATED fund, CREDIT or DEBIT by the sign of `diff`, amount `|diff|`, reference `legacy-opening:{wallet_id}`, and a note recording the difference;
   - a matching `audit_logs` row.

   Stored balances are never changed.
6. **Constraints.** The four new ledger columns become NOT NULL. The Float columns become nullable, and `wallets.balance` keeps its default.
7. **Summary.** It prints the totals before and after, and **aborts if they differ**.

`downgrade()` (development and test only):
- rebuilds the Float values from paise, so rows written after the upgrade survive;
- deletes only the opening-balance rows, so a later re-upgrade passes pre-flight;
- drops the new columns, and keeps the backup tables.

### Models
- **New** [payment_order.py](../../backend/app/models/payment_order.py), registered in `models/__init__.py`.
- **[wallet.py](../../backend/app/models/wallet.py):** the two fund columns, the four ledger columns, the legacy Float columns now nullable, and `FUND_REAL` and `FUND_SIMULATED` constants.
- **[ride.py](../../backend/app/models/ride.py):** `fare_paise` and `activation_source`.
- **[dock.py](../../backend/app/models/dock.py):** `Dock.is_demo` and `Vehicle.is_demo`.

The new constraints in `_0003` (step 7) will be mirrored in the models then.

### [money.py](../../backend/app/core/money.py)
- **`to_paise()`:** exact. It accepts Decimal, int or str, and refuses floats, bools, NaN and Infinity. It also refuses more than 2 decimal places instead of rounding silently. Trailing zeros (for example `2.500`) are fine.
- **`legacy_float_to_paise()`:** rounds ROUND_HALF_UP, matching the migration's `ROUND(numeric)`. It is used only by tooling and by the step-3 bridge below.
- **`paise_to_rupees()`:** converts paise to an exact two-place Decimal.

### [money_reconciliation_report.py](../../backend/scripts/money_reconciliation_report.py) (read-only)
- It runs entirely inside one `SET TRANSACTION READ ONLY` transaction and writes JSON plus a CSV with one row per wallet.
- It reports:
  - Float totals against paise totals;
  - each fund's balance against the sum of its own ledger rows;
  - each wallet's latest `balance_after_paise` against its aggregate;
  - rounding differences;
  - opening-balance adjustments;
  - backup tables and their row counts.
- Exit codes: 0 when everything reconciles, 1 on a fund mismatch, 2 if the schema isn't migrated.
- It can run in production, since cutover step 5 requires it there.

### Other changes
- **[alembic/env.py](../../backend/alembic/env.py)** takes the target URL from, in order: `config.attributes["database_url"]` (tests), `-x dburl=…` (one-off command line), then settings. When migrations run inside the test process, Alembic no longer disables the app's loggers.
- **`alembic.ini`:** added `path_separator = os`, which removes an Alembic deprecation warning.
- **[pytest.ini](../../backend/pytest.ini):** added the `postgres` marker (resolved decision 1: keep this file).
- **New [tests/pg/](../../backend/tests/pg/) suite:**
  - It needs `TEST_DATABASE_URL`. It drops and recreates the `public` schema of that disposable database for each test.
  - It runs Alembic for real. Sync tests use their own engines.
- **[deferred-contract-migration.md](deferred-contract-migration.md):** specifies the Float-dropping migration, which is not in this release.

### Tests added
**[test_migrations_stage1.py](../../backend/tests/pg/test_migrations_stage1.py)** (PostgreSQL):
- Fresh upgrade to head.
- Upgrade from `20261013_0001` with seeded legacy data. The data includes:
  - a wallet the ledger doesn't fully explain (a 10-paise gap);
  - the Float artefact `0.1 + 0.2` with no ledger at all;
  - a `razorpay:*` row;
  - a user with no wallet;
  - ACTIVE, COMPLETED, PENDING, cancelled-after-start and EXPIRED rides.

  It asserts:
  - SIMULATED backfill with REAL at 0, and both opening rows with their audit rows;
  - every wallet's ledger reconciles exactly;
  - the LEGACY mapping, `fare_paise`, the backup table row counts, and the nullability changes.
- Pre-flight aborts (negative balance, ACTIVE ride without `started_at`, vehicle not `IN_RIDE`, reserved reference prefix). Each asserts the database is still at `20261013_0001`, with no backups and no new table.
- An existing backup name aborts the migration.
- Upgrade → downgrade → upgrade leaves **two distinct backup sets**, each with the correct row counts.
- `_0002` downgrade.
- The reconciliation report on migrated data: 0 mismatches, a 40-paise credit total, and CSV output. A tampered balance is reported, never repaired.

**[test_money.py](../../backend/tests/core/test_money.py):** 28 cases covering exactness, refusals and ROUND_HALF_UP.

## Deviations
1. **Temporary "bridge" in [wallet/repository.py](../../backend/app/wallet/repository.py).**
   - The new ledger columns are NOT NULL, as the plan requires, but the existing wallet service (rewritten in step 4) writes only Floats.
   - So that the app and its tests keep working between steps 3 and 4, the repository now also writes the paise columns from the Float values, books everything to SIMULATED, and leaves REAL at 0. That matches how the migration classifies all existing money.
   - It is marked `STAGE 1 STEP 3 BRIDGE` and is **removed in step 4**.
2. **`seed_dev_data.py` and `topup_user_by_phone.py` cannot insert ledger rows right now.** They build `WalletTransaction` objects without the new NOT NULL columns. Step 4 rewrites them as the plan requires (paise, SIMULATED fund, and refusal in staging and production). Neither is used by the app or the tests.
3. **Extra pre-flight checks beyond the plan,** for safety:
   - ledger amounts that round to 0 paise (they would break the `amount_paise > 0` CHECK added in `_0003`);
   - a NULL `balance_after`;
   - a ledger `type` that isn't CREDIT or DEBIT (the signed sum depends on it);
   - an abort if the totals before and after differ.
4. **Backup names have one-second resolution,** as the plan specifies. A re-run within the same second aborts instead of overwriting, which is collision-safe by design. The test waits 1.1 s between upgrades.
5. **The `postgres` marker and `tests/pg/` arrived now** rather than in step 10, because the step-3 gate needs them. Step 10 adds the CI job that runs them.
6. **`fare_paise` and `activation_source` are not yet written by the ride flows.** They are nullable, and the database CHECK that requires them for ACTIVE and COMPLETED rides comes in `_0003` (step 7). The ride flows set them in step 5.

## Not verified
- The migration hasn't run against a copy of real production data. Do that in the rehearsal before cutover, together with the reconciliation sign-off.
