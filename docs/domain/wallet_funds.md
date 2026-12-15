# Wallet funds (Stage 1)

**Audience:** backend and app developers, and operators reading wallet data.

## Two isolated funds
Every wallet holds two balances, both stored as integer **paise**:

| Fund | Column | What it is | Stage 1 |
|---|---|---|---|
| `REAL` | `wallets.real_balance_paise` | Real money | Always 0: no path can credit it |
| `SIMULATED` | `wallets.simulated_balance_paise` | Demo credit, never real money | Simulated top-ups and every pre-Stage-1 balance |

Rules:
- **No fallback and no cross-subsidy.** A debit names exactly one fund and fails if that fund is short, even when the other fund could cover it.
- **A fund can never go negative.** The change is a single conditional `UPDATE … WHERE balance + delta >= 0`, made under the wallet row lock. Migration `_0003` adds a database CHECK as well.
- **The aggregate is for display only.** The API field `balance` is `real + simulated` in rupees, and nothing is ever charged against the aggregate.
- **Every movement has one immutable ledger row** (`wallet_transactions`), written in the same transaction as the balance change:
  - `fund_type`: the fund moved;
  - `amount_paise`: always greater than 0, with `type` CREDIT or DEBIT;
  - `fund_balance_after_paise`: the moved fund after the row;
  - `balance_after_paise`: the aggregate after the row, which is what the legacy `balance_after` always meant.

## Which fund each source moves
Enforced in a single place, `app/wallet/funds.py` plus `WalletService._validate`. Migration `_0003` adds database CHECKs: SIMULATED_TOPUP, LEGACY_OPENING_BALANCE and LEGACY_TOPUP must be SIMULATED, and TOPUP must be REAL.

| Source | Fund | Notes |
|---|---|---|
| `SIMULATED_TOPUP` | SIMULATED | `POST /payments/simulated/orders/{id}/confirm` only |
| `TOPUP` | REAL | Razorpay webhook. Refused until `real_payments_ready()` (Stage 3). |
| `RIDE_FARE` | From the ride's `activation_source` | SIMULATED → SIMULATED, HARDWARE → REAL, LEGACY → SIMULATED |
| `ADMIN_ADJUSTMENT` | Explicit `fund_type` | A REAL credit is refused (409 `WALLET_REAL_FUNDS_DISABLED`) and audited |
| `LEGACY_OPENING_BALANCE` | SIMULATED | Written only by migration `20261212_0002` |
| `LEGACY_TOPUP` | SIMULATED | Top-ups made before Stage 1 (from `/wallet/topup` or `razorpay:*` webhooks), relabelled by migration `20261212_0002` so that `TOPUP` always means REAL. The original source is kept in the backup table. Never written by the application. |
| `REFUND` | Refused in Stage 1 | See [Refunds](#refunds-future-not-implemented) |

**REAL credit gate.** Any REAL credit, whatever its path, requires `real_payments_ready()`: implemented payment prerequisites, `RELEASE_STAGE >= 3` and an approval ID. Until then the attempt is refused. Its audit row (`WALLET_REAL_CREDIT_DENIED`) is committed before the error, so it survives the request's rollback.

## Legacy money
All balances and ledger rows from before Stage 1 became SIMULATED in migration `_0002`, including rows with `razorpay:*` references. There was no prefix inference: that credit is unverified, so it can never pay for a real (hardware) ride.

Where a stored balance was not explained by its ledger, one `LEGACY_OPENING_BALANCE` row (plus an audit row) records the difference. Stored balances were never altered.

## Revenue
Admin revenue counts the **REAL fund only**: `total_recharged`, `total_spent`, `total_refunded` and `net_platform_balance_held`, all 0 in Stage 1. Demo activity is reported separately as `simulated_credits` and `simulated_ride_debits`, and is never revenue.

## Refunds (future, not implemented)
There is no refund feature in Stage 1, and `WalletService` refuses the `REFUND` source. When refunds are built, each refund must:
1. credit the **same fund** as the original transaction;
2. be for an amount no larger than the original, counting any earlier partial refunds;
3. carry a unique reference that ties it to the original, for example `refund:{original_txn_id}:{n}`;
4. be audit-logged with the actor and reason.
