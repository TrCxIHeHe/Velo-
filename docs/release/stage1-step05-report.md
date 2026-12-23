# Stage 1, step 5 report: rides (S-H07, S-H08, S-H09)

**Plan step:** router error propagation; ride token, activation (simulated and hardware), end and recovery under the lock order; fund mapping; Redis policy; notifications after commit.
**Gate:** ride unit tests plus PostgreSQL concurrency tests. **Met.**

## Results

| Check | Result |
|---|---|
| SQLite suite | **391 passed**, 24 skipped (the PostgreSQL tests) |
| PostgreSQL suite (`-m postgres`) | **24 passed** in 3 consecutive full runs, after the reconciliation tie fix below. The ride and wallet concurrency files also passed 6 times in a row. |
| Ruff | Step-5 files clean, apart from one `B008` in `ride/router.py` (`Depends` in an argument default) that was already in the baseline. Repo total **97** (step 4: 106). |

## What was done, and how

### Ride service ([ride/service.py](../../backend/app/ride/service.py), rewritten)

**Token request (S-H07):**
- Retires stale PENDING rides. Only an ACTIVE ride blocks a new token.
- Takes **origin (and destination) dock `FOR SHARE`**, in ascending ID order.
- Decides `unlock_mode`:
  - **demo dock** → SIMULATED, if the simulator is on (else 503 `RIDE_UNLOCK_UNAVAILABLE`) and the demo policy allows the user (else 403 `RIDE_SIMULATION_FORBIDDEN`);
  - **real dock** → HARDWARE if `HARDWARE_ENABLED`, else 503.

  No PENDING ride is created when neither applies.
- A destination dock of the other class gives 409 `RIDE_END_DOCK_CLASS_MISMATCH`.
- The vehicle availability check is class-filtered and **does not lock**.
- Affordability is checked against the **fund implied by `unlock_mode`**.
- `IntegrityError` is **narrowed to `uq_rides_one_open_per_user`**: the PostgreSQL constraint name, or the SQLite column message. Any other integrity error is re-raised.
- The response adds `unlock_mode`.
- `float()` is no longer applied to the accepted fare; `Numeric` receives a `Decimal`.

**Activation (S-H09), shared by both paths (`_activate_pending_ride`):**
- **Lock order:** dock S → ride U → vehicle `FOR UPDATE OF vehicles SKIP LOCKED` (with `vehicle.is_demo = dock.is_demo`, in this dock) → slot U.
- **One CAS UPDATE** sets `status=ACTIVE`, `vehicle_id`, `started_at` and `activation_source` together.
- Then the canonical change (the vehicle's `slot_id` becomes NULL), then the mirror (`is_occupied=false`).
- Commits, **then** notifies.
- **No vehicle:** the ride becomes CANCELLED and is **committed explicitly**, then 409 `VEHICLE_UNAVAILABLE`.
- **Hardware confirm:**
  - refused at demo docks (409 `RIDE_DOCK_IS_DEMO`);
  - its CAS also matches `ride_token_jti` and `start_dock_id`;
  - legacy JWT tokens are still accepted.
- **New `simulate_unlock(user, ride_id)`:**
  - errors: 503 `RIDE_SIMULATOR_DISABLED`, 403 policy, 403 `RIDE_FORBIDDEN` (not the owner), 409 `RIDE_DOCK_NOT_DEMO`, 409 `RIDE_INVALID_STATE`, 409 `VEHICLE_UNAVAILABLE`;
  - a stale token is expired, the expiry is committed explicitly, and the call returns 409;
  - the notification reads "Demo ride started — simulated, no physical unlock."

**Redis:**
- `_acquire_token_key` is a fast filter. On a `RedisError` it logs a warning and continues.
- On any failure after the key was taken, `finally` deletes it.
- The DB CAS is the correctness boundary.

**End and recovery (S-H08):**
- **Lock order:** end dock S → ride U → vehicle U → canonical free slot `FOR UPDATE OF dock_slots SKIP LOCKED` → wallet U.
- **Before the first write**, it checks:
  - the class rule;
  - the planned destination and pricing;
  - the free slot;
  - the wallet: it exists, the currency matches, and the **fund-specific balance** covers the fare.
- **Writes:** the CAS to COMPLETED (with `fare_paise`), vehicle placement (canonical then mirror), the debit, and the audit row.
- `fare_amount` (Float) is **no longer written**. The API still serves `fare_amount`, now derived from `fare_paise`.
- Insufficient funds leaves the ride ACTIVE, as before.
- Admin recovery uses the same path, and locks the dock before the ride.
- After commit:
  - the end-of-ride notification names the fund ("demo credit" or "wallet balance");
  - the low-balance check uses the debited fund.

**Fund mapping:**
- `RIDE_FUND_BY_ACTIVATION_SOURCE` maps SIMULATED → SIMULATED, HARDWARE → REAL and LEGACY → SIMULATED.
- `fund_for_ride()` raises `RideFundUnresolvedError` (500) for anything unmapped, NULL included.
- **The step-4 bridge is removed.**

**Quotes:**
- Add `fare_paise`, `funding_fund_type` and the fund-specific `wallet_balance_paise`.
- `sufficient_balance` uses **only** the fund-specific balance. `wallet_balance` stays the aggregate.
- Accepting a quote locks destination dock S, then ride U, and enforces the class rule.

### Repositories
- **[dock/repository.py](../../backend/app/dock/repository.py):**
  - `find_by_id_for_share` and `find_by_id_for_update`;
  - `find_free_slot` and `count_available_slots` now use the **canonical** query: a slot is free when no vehicle has its `slot_id`;
  - `lock_slot` and `set_slot_mirror`;
  - `find_available_in_dock(dock, is_demo=…, lock=…)` uses the battery threshold from settings.
- **[ride/repository.py](../../backend/app/ride/repository.py):** `transition()` accepts `extra_where`. The unused `update()` is **removed**, so terminal rides cannot be reopened.

### Routers
- **[ride/router.py](../../backend/app/ride/router.py), [admin/router.py](../../backend/app/admin/router.py), [dock/router.py](../../backend/app/dock/router.py) and [pricing/router.py](../../backend/app/pricing/router.py):** all `except AppException` wrappers are removed, so errors propagate and `get_db()` rolls back.
- New route `POST /rides/{ride_id}/simulate-unlock`, rate-limited to 10/min.
- `/rides` list `limit` is now bounded to 1–100.

### Schemas
- `RideTokenResponse.unlock_mode`.
- `FareQuoteResponse` adds `fare_paise`, `funding_fund_type` and `wallet_balance_paise`.

### Tests
**Moved to the new rules:**
- The shared `world` fixture now builds **demo** docks and vehicles, turns the simulator on, and starts rides through `simulate_unlock`.
- The hardware-specific files run on the hardware path, with `hardware_enabled` and the new test-only `fund_real` (HARDWARE rides are paid from REAL):
  - `test_ride_token_lifecycle.py`;
  - `test_ride_token_replay_protection.py`;
  - `test_cancel_activation_race.py`;
  - `test_ride_lifecycle_notifications.py`;
  - `test_end_ride_transactions.py`;
  - `test_dock_vision_decode_and_debug.py`.
- "Someone else docked" now places a real vehicle, not just the mirror flag.

**New [test_stage1_ride_rules.py](../../backend/tests/ride/test_stage1_ride_rules.py) (19 tests):**
- unlock modes; 503 at a real dock with hardware off, and no ride created; simulator off; the production allowlist;
- token destination class; simulated tokens need SIMULATED funds;
- simulate-unlock errors (forbidden, disabled, double activation); refused at a real dock; hardware confirm refused at a demo dock;
- no vehicle gives CANCELLED, persisted;
- the end class rule (end and quote); a simulated ride debits **only** SIMULATED, with the quote's fund fields; REAL cannot cover a short SIMULATED fund;
- a LEGACY ride is refused at a demo dock, ends at a real dock, and debits SIMULATED;
- a NULL source gives 500 `RIDE_FUND_UNRESOLVED` with no debit;
- the exact fund mapping; Redis down still activates exactly once; a failure releases the Redis key;
- `IntegrityError` narrowing.

**New PostgreSQL [test_rides_pg.py](../../backend/tests/pg/test_rides_pg.py) (8 tests):**
- the partial index exists;
- 5 parallel token requests give 1 open ride;
- parallel simulate-unlocks on a dock with one vehicle give 1 ACTIVE and 1 `VEHICLE_UNAVAILABLE`;
- 4 concurrent hardware confirms of one token, **without Redis**, give 1 activation;
- 3 concurrent ends give 1 completion and 1 debit;
- insufficient funds, a full dock, and an injected failure after every write each leave ride, vehicle, slot and wallet **unchanged**.

### Other fixes
- **[money_reconciliation_report.py](../../backend/scripts/money_reconciliation_report.py):** the "latest ledger row" check was order-dependent when two rows share a `created_at`. It caused one intermittent test failure. It now passes if any row at the latest timestamp equals the aggregate. This is a real-data correctness fix, not only a test fix.
- **[ADR-004](../decisions/ADR-004-stage1-simulation-and-funds.md)** records the capability gates, fund isolation, simulation, the Redis policy, the lock order and the transaction rules.

## Deviations
1. **The plan's `require_hardware_enabled` dependency** was already added in step 1; nothing new here.
2. **Error for someone else's ride on simulate-unlock.** The plan's error list for simulate-unlock doesn't mention ownership. It returns 403 `RIDE_FORBIDDEN`, consistent with the other ride routes.
3. **The demo policy check comes before 503 on the token request.** At a demo dock with the simulator on, a user outside the production allowlist gets 403 `RIDE_SIMULATION_FORBIDDEN` rather than the generic 503. It's more precise, and still no ride is created.
4. **Simulate-unlock with no vehicle** cancels the ride, the same as hardware confirm does. The plan only names the confirm path. Otherwise the PENDING ride would block the user until it expired.
5. **Placement helpers arrived early.** Activation and end now write the canonical `vehicles.slot_id` first and then the mirror, through `set_slot_mirror`. The full `place_vehicle`/`remove_vehicle` helpers, the class checks at placement and moving every other slot writer (admin add-vehicle and scripts) are step 7, as planned.
6. **Auth routes still catch `AppException`.** Refresh-family revocation currently relies on `get_db()` committing. Step 6 replaces that with an explicit commit, then removes the catch.
7. **`dock_vision/router.py` keeps one inner `except AppException`.** It is inside the hardware scan flow, which records scan outcomes; that route is disabled in Stage 1.

## Not verified
- The Flutter app's handling of `unlock_mode` and simulate-unlock (step 9).
