# Stage 1, step 4 report: wallet funds and simulated payments (S-H05, S-H06)

**Plan step:**
- the WalletService fund API, `apply_delta`, and the upsert `get_or_create`;
- simulated payments, and topup returning 410;
- the Razorpay refactor to `credit(REAL, TOPUP)` behind the gate;
- admin adjust with `fund_type`, the revenue split, and guarded scripts.

**Gate:** wallet and payment unit tests plus PostgreSQL tests. **Met.**

## Results

| Check | Result |
|---|---|
| SQLite suite | **372 passed**, 16 skipped (the PostgreSQL tests) |
| PostgreSQL suite (`-m postgres`, PostgreSQL 16 container) | **16 passed**: 10 migration and reconciliation tests, plus 6 new concurrency tests |
| Ruff | Step-4 files clean, apart from one `BLE001` (blind `except`) already present in `topup_user_by_phone.py`'s `main()`. Repo total **106** (step 3: 115). |
| Scripts smoke test (PostgreSQL) | The seed credits ₹1000 as SIMULATED and marks its docks and vehicle `is_demo=true`. The top-up adds 25,050 paise SIMULATED, with REAL at 0. |

## What was done, and how

### Wallet core
**[app/wallet/funds.py](../../backend/app/wallet/funds.py)** is the single source-to-fund table:
- `SIMULATED_TOPUP` → SIMULATED;
- `TOPUP` → REAL;
- `RIDE_FARE` and `ADMIN_ADJUSTMENT` → fund chosen by the caller;
- `REFUND` and `LEGACY_OPENING_BALANCE` → forbidden.

**[repository.py](../../backend/app/wallet/repository.py):**
- **`ensure()` / `get_or_create()`** use `INSERT … ON CONFLICT (user_id) DO NOTHING` (the PostgreSQL or SQLite dialect insert), so concurrent first requests never raise and never create two wallets.
- **`apply_delta(wallet_id, fund, delta)`** is one `UPDATE … WHERE fund + delta >= 0 RETURNING real, simulated`. No row returned means insufficient funds.
- **`insert_entry()`** writes paise columns only. The legacy Float columns stay NULL from now on. A violation of the unique reference constraint maps to `DuplicateReferenceError`, matched on the PostgreSQL constraint name or the SQLite column name.
- **`sum_paise(source, fund, type)`** feeds admin revenue.
- **The step-3 bridge is removed.**

**[service.py](../../backend/app/wallet/service.py):**
- `credit()` and `debit()` take an explicit `fund` and `source`. Amounts must be integer paise greater than 0; bools and floats are refused.
- A REAL credit without `real_payments_ready()` writes the `WALLET_REAL_CREDIT_DENIED` audit row, **commits it explicitly**, then raises 409 `WALLET_REAL_FUNDS_DISABLED`.
- Order of operations:
  1. wallet `FOR UPDATE`;
  2. reference pre-check;
  3. `apply_delta`;
  4. ledger row (the aggregate and the fund balance after);
  5. audit.
- **`debit_for_ride(…, fund=…)`** takes the fund explicitly.
- **`admin_adjust(amount_paise signed, fund, reference_id, …)`.**
- **`check_sufficient_for_ride(user, fund)`** checks one fund only.
- **`top_up()` is removed.**

**[schemas.py](../../backend/app/wallet/schemas.py):**
- `WalletResponse` adds `balance_paise`, `real_balance_paise` and `simulated_balance_paise`. `balance` is still the aggregate in rupees, now derived from paise.
- Transaction items add `amount_paise`, `balance_after_paise`, `fund_type` and `fund_balance_after_paise`. `amount` and `balance_after` keep their meanings.
- `AdminAdjustRequest`:
  - `fund_type` and `reference_id` are **required**;
  - give exactly one of `amount_paise` (StrictInt) or `amount` (Decimal, at most 2 dp);
  - `limit` on transactions is now bounded to 1–100.

**[router.py](../../backend/app/wallet/router.py):**
- **`POST /wallet/topup` → 410 `WALLET_TOPUP_DISABLED`.** This is the intentional breaking change. The body is ignored, and authentication is still required.
- **Routes no longer catch `AppException`.** Errors propagate, `get_db()` rolls back, and the global handler returns the same envelope.

### Simulated payments
**[core/demo_policy.py](../../backend/app/core/demo_policy.py):** `simulation_allowed(user)` is true outside production. In production it is true only for a user UUID or E.164 phone in `DEMO_USER_ALLOWLIST`.

**[payments/repository.py](../../backend/app/payments/repository.py):** `PaymentOrderRepository`, including `daily_committed_paise`. That sum covers:
- CREDITED orders with `credited_at` inside the window;
- PENDING orders that are still live (`expires_at > now`) and were created inside the window.

Expired PENDING orders never count.

**[payments/simulated_service.py](../../backend/app/payments/simulated_service.py):**
- **Create:** checks the provider is simulated (503), then the policy (403), then `1 ≤ amount ≤ max` (400). It then ensures and locks the wallet, which serialises the cap check per user, and checks the cap (409). Finally it creates a PENDING order expiring after the TTL.
- **Confirm:** locks the order (`payment_order` → `wallet`, the global lock order).
  - Someone else's order, or a missing one, gives 404.
  - An already-CREDITED order returns the same result with no new ledger row.
  - An order past its expiry is set to EXPIRED, **committed explicitly**, and gives 409.
  - Otherwise it runs `credit(SIMULATED, SIMULATED_TOPUP, reference simulated-order:{id})` and sets CREDITED, `credited_at` and `wallet_transaction_id`. That last column is UNIQUE, so the database backs the "credit at most once" rule.

**Routes** in [payments/router.py](../../backend/app/payments/router.py):

| Route | Success response |
|---|---|
| `POST /payments/simulated/orders` | 201 |
| `POST /payments/simulated/orders/{id}/confirm` | `{order, wallet, simulated: true}` |
| `GET /payments/simulated/orders/{id}` | the order |

### Razorpay (retained, disabled)
- `/payments/orders` and `/payments/webhook` return 503 `PAYMENTS_PROVIDER_DISABLED` unless `PAYMENTS_PROVIDER=razorpay`, which the config validator refuses in this release. The webhook is refused before its body is read.
- `CreateOrderRequest.amount_paise` is a StrictInt, and the gateway takes paise with no float maths.
- The webhook credits `int(payment.amount)` paise through `credit(fund=REAL, source=TOPUP, reference razorpay:{id})`, so the REAL gate applies there too.

### Admin revenue
- `total_recharged`, `total_spent`, `total_refunded` and `net_platform_balance_held` now count the **REAL fund only**, so they are 0 in Stage 1.
- New fields `simulated_credits` and `simulated_ride_debits` report demo activity.

### Rides (minimal changes; step 5 rewrites this area)
- The fare is converted with `to_paise()`. `fare_paise` is persisted, and the debit takes an explicit fund.
- `RIDE_FUND_BY_ACTIVATION_SOURCE` (SIMULATED → SIMULATED, HARDWARE → REAL, LEGACY → SIMULATED) is now the single dict in `ride/service.py`. An unmapped value raises `RideFundUnresolvedError`.
- `RideResponse` adds `fare_paise`, `accepted_fare_paise` and `activation_source`. `fare_amount` is derived from `fare_paise`.
- The fare quote's `wallet_balance` is the aggregate, now computed from paise.

### Scripts
- New [scripts/_dev_only.py](../../backend/scripts/_dev_only.py) makes `seed_dev_data.py`, `topup_user_by_phone.py` and `cancel_stuck_ride.py` exit with code 2 in staging or production.
- The seed writes SIMULATED paise, uses `ADMIN_ADJUSTMENT` (the old `TOPUP` source now means REAL), and marks its docks and vehicle `is_demo=true`.
- The top-up script uses `WalletService.credit(SIMULATED)`.

### Tests
**Test infrastructure:**
- The test `get_db` override now **mirrors production commit and rollback**, as the plan requires.
- New `razorpay_enabled` fixture: stage-3 settings are patched onto the validated settings object, as decided.
- New [tests/funding.py](../../backend/tests/funding.py) replaces `top_up()` in tests: SIMULATED funding through the real `credit()` path.

**Rewritten tests:**

| File | Covers |
|---|---|
| [test_wallet_service.py](../../backend/tests/wallet/test_wallet_service.py) | Zero/zero wallet; idempotent ensure; paise ledger with Floats left NULL; duplicate reference; invalid amounts; all six source/fund violations; REAL credit refused with the audit row surviving rollback; no cross-subsidy in either direction; ride debit; insufficient funds; missing wallet; currency mismatch; admin adjust; fund-specific sufficiency |
| [test_wallet_router.py](../../backend/tests/wallet/test_wallet_router.py) | 410 with the exact envelope and no balance or ledger change; paise transaction list; required `fund_type` and `reference_id`; amount forms (dp > 2, float, both, neither → 422); REAL refused with 409 plus an audit row; a failed admin debit fully rolled back |
| [test_wallet_audit_and_constraints.py](../../backend/tests/wallet/test_wallet_audit_and_constraints.py) | Audit rows; the legacy CHECK; the database-level duplicate reference |

**New tests:**
- [test_simulated_payments.py](../../backend/tests/payments/test_simulated_payments.py):
  - create and confirm; repeat confirm makes one ledger row, linked to the order;
  - another user's order gives 404;
  - expiry gives 409, and EXPIRED persists;
  - amount limits; strict integer amounts;
  - the daily cap, with live PENDING orders counted and expired ones excluded;
  - the production allowlist by phone and by UUID;
  - provider disabled gives 503;
  - revenue excludes simulated credit.
- [test_payments_router.py](../../backend/tests/payments/test_payments_router.py): Stage 1 gives 503, even for a correctly signed webhook. The stage-3 behaviour stays covered under `razorpay_enabled`.
- [test_payments_service.py](../../backend/tests/payments/test_payments_service.py): the webhook credits REAL at stage 3 and is refused at stage 1.
- **PostgreSQL** [test_wallet_payments_pg.py](../../backend/tests/pg/test_wallet_payments_pg.py):
  - 5 concurrent confirms give **one** credit;
  - 6 concurrent first-time creates against a ₹300 cap give exactly 3 orders, 1 wallet and no 500;
  - 4 concurrent ₹60 debits on ₹100 give exactly 1 success and ₹40 left;
  - a duplicate-reference race credits once, and every loser gets `DuplicateReferenceError`;
  - a ledger failure after `apply_delta` rolls the balance back;
  - 8 concurrent `get_balance` calls create one wallet.
- [test_dev_script_guard.py](../../backend/tests/core/test_dev_script_guard.py).

### Docs
- [docs/domain/wallet_funds.md](../domain/wallet_funds.md): the fund rules, the source table, legacy money, revenue, and the future refund rule.
- [docs/api/common.md](../api/common.md): 410 and the 503 codes, plus the documented "disabled for security" exception to the 6-month deprecation policy.

## Deviations
1. **Bridge in `ride/service.py`, marked `STAGE 1 STEP 4 BRIDGE`.** Step 5 removes it.
   - Rides activated by the current hardware path still get `activation_source = NULL`, because step 5 adds the recording. Their fare is debited from SIMULATED, consistent with how all pre-Stage-1 money is treated.
   - The token request's minimum-balance check also uses SIMULATED until step 5 adds `unlock_mode`.
   - Without the bridge, every existing ride flow would fail: HARDWARE maps to REAL, and REAL cannot be funded in Stage 1. That is the documented Stage 2 funding gap.
2. **The ride API additions** (`fare_paise`, `accepted_fare_paise`, `activation_source` on `RideResponse`) came now rather than in step 5, because the new paise ledger assertions needed `fare_paise`.
3. **Audit action names changed for credits and debits:**
   - credits now log `WALLET_CREDIT_<SOURCE>`, for example `WALLET_CREDIT_SIMULATED_TOPUP`;
   - debits now log `WALLET_DEBIT_<SOURCE>`, for example `WALLET_DEBIT_RIDE_FARE` (unchanged);
   - `WALLET_TOPUP` no longer exists, since the route is gone;
   - `WALLET_ADMIN_ADJUST` is kept;
   - `WALLET_REAL_CREDIT_DENIED` is new.
4. **Extra hardening:** `/wallet/transactions` now bounds `limit` to 1–100 and `skip` to ≥ 0.
5. **The Flutter app still calls `POST /wallet/topup`.** Until step 9, top-up from the app shows the 410 error. Everything else in the app is unaffected, because the response fields were only added to.
6. **The scripts still write `dock_slots.is_occupied` directly.** Step 7 moves every slot writer to the slot helpers.
7. **Concurrent duplicate Razorpay webhooks.** The pre-check under the wallet lock handles retries. If two identical webhooks truly race, the loser's `DuplicateReferenceError` is swallowed as before. The rule that "a REAL credit needs `real_payments_ready()`" means none of this is reachable in Stage 1.

## Not verified
- The Flutter client against the new endpoints (step 9).
