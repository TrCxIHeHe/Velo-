# Deferred: money CONTRACT migration (not in Stage 1)

**Status:** specified only. This migration is **not in the repository**, and Stage 1 ships only the *expand* migrations (`20261212_0001`, `_0002` and `_0003`).
**Audience:** the engineer who implements it, and the release owner who signs off.

## Why it is deferred
- Stage 1 moves money to integer paise with an expand-then-contract change.
- The expand step (`20261212_0002`) adds paise and fund columns, backfills them, and keeps the legacy Float columns, now nullable.
- After Stage 1, the application writes **paise only**, so the Float columns go stale.
- Dropping the Float columns is irreversible. It must wait until the Stage 1 data has been reconciled and signed off in production.

## Preconditions (all required, recorded in the release checklist)
1. Stage 1 has run in production for at least one full reconciliation cycle.
2. `scripts/money_reconciliation_report.py` reports `fund_mismatches = 0` and `latest_aggregate_mismatches = 0`, and an operator has signed off on the report.
3. No code path reads `wallets.balance`, `wallet_transactions.amount`, `wallet_transactions.balance_after` or `rides.fare_amount`. Verify with `grep` and tests before writing the migration.
4. There is a verified `pg_dump` from immediately before the migration, and the isolated restore drill has passed (see `docs/deployment/production.md` §8).
5. The `legacy_backup_*` tables have been exported off the server, for example with `pg_dump -t 'legacy_backup_*'`. Whether to drop them is a separate, explicit decision; this migration does not drop them.

## What it will do
In a new revision after `20261212_0003`:

1. **Pre-flight.** Abort if any wallet's fund balance differs from its signed fund-ledger sum, which is the same check the reconciliation report makes.
2. **Drop the legacy columns:**
   - `wallets.balance`;
   - `wallet_transactions.amount` and `wallet_transactions.balance_after`, plus the legacy CHECK `ck_wallet_txn_amount_positive` on `amount` (the paise CHECK from `_0003` replaces it);
   - `rides.fare_amount`.
3. **Leave alone** `rides.accepted_fare_amount` and `dock_pair_fares.amount`. They are exact `NUMERIC(10,2)` and are not Float.
4. **Downgrade** re-adds the columns as nullable and rebuilds them from paise (`paise / 100.0`). Production rollback remains restore-from-dump.

## API impact
None. The legacy rupee fields (`balance`, `amount`, `balance_after` and `fare_amount`) are already served from paise in Stage 1. They stay in the API, and their eventual removal follows the normal 6-month deprecation policy in `docs/api/common.md`.
