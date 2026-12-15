# Stage 1, step 7 report: invariants and inventory (S-H11)

**Plan step:**
- migration `_0003`: pre-flight, mirror sync, and the CHECKs including activation state;
- the slot helpers;
- inventory classification, and locking for reclassification;
- `audit_invariants.py`.

**Gate:** invariant and inventory tests on PostgreSQL. **Met.**

## Results

| Check | Result |
|---|---|
| SQLite suite | **416 passed**, 62 skipped (the PostgreSQL tests) |
| PostgreSQL suite (`-m postgres`) | **62 passed**. The reclassification race file passed 5 runs in a row. |
| Ruff | New step-7 code is clean. The remaining hits in touched files were already present: `BLE001` in the scripts, `F541` in `seed_dev_data.py`, `RUF059` in `test_cancel_activation_race.py`, and the models' `F821`. Repo total **90** (step 5: 97). |
| Migration head | **`20261212_0003`** (Stage 1 head) |
| Seed smoke test (PostgreSQL) | Works on both a fresh and an existing database, with 0 slot-mirror rows out of step |

## What was done, and how

### Migration `20261212_0003_domain_invariants` (complete)
[20261212_0003_domain_invariants.py](../../backend/alembic/versions/20261212_0003_domain_invariants.py) runs as one transaction and works only on PostgreSQL.

1. **Pre-flight.** For **every** new CHECK it counts the violating rows and reports a sample. It also checks for duplicate `(dock_id, slot_number)`, and for vehicles docked in a dock of the other class. It aborts with the full report and repairs nothing.
2. **Mirror sync.** `is_occupied := EXISTS(vehicle with that slot_id)` is applied only to rows that differ, and the corrected count is printed.
3. **Constraints.** 15 CHECKs, as in the plan plus one (see Deviation 1):

   | Table | Constraints |
   |---|---|
   | `rides` | status values; `activation_source` values; `ck_rides_activation_source_state` |
   | `vehicles` | status values; battery 0–100 |
   | ledger | type; source; fund; `amount_paise > 0`; the source↔fund CHECKs for SIMULATED_TOPUP, TOPUP, LEGACY_OPENING_BALANCE and **LEGACY_TOPUP** |
   | `wallets` | both funds ≥ 0 |

   Plus UNIQUE `uq_dock_slots_dock_slot_number`.
4. **Refresh tokens** (from step 6): `rotated_at`, and the `family_id` index.
5. **Downgrade** drops all of the above.

`uq_rides_one_open_per_user` is asserted by a test, not recreated.

### Models mirror the constraints
Each `__table_args__` now holds the same CHECK and UNIQUE rules, so SQLite tests enforce them too:
- **[ride.py](../../backend/app/models/ride.py):** `RIDE_STATUS_CHECK`, `ACTIVATION_SOURCE_VALUE_CHECK` and `ACTIVATION_STATE_CHECK`.
- **[dock.py](../../backend/app/models/dock.py):** vehicle status and battery; the `dock_slots` UNIQUE.
- **[wallet.py](../../backend/app/models/wallet.py):** `LEDGER_SOURCES`, and all the ledger and wallet CHECKs.

### Slot helpers: the only writers of slot state
In [dock/repository.py](../../backend/app/dock/repository.py):
- **`place_vehicle(vehicle, slot)`:** slot's dock S → vehicle U → slot U. Then:
  - a **canonical** check that no other vehicle has this `slot_id` (else `DOCK_SLOT_OCCUPIED`);
  - a class check `vehicle.is_demo == dock.is_demo` (else 409 `INVENTORY_CLASS_MISMATCH`);
  - write `vehicle.slot_id`, then the mirror.

  A stale mirror is corrected and a warning is logged. The UNIQUE on `vehicles.slot_id` is the backstop.
- **`remove_vehicle(vehicle)`:** (dock S) → vehicle U → slot U → clear `slot_id` → mirror false.
- **`place_locked` / `remove_locked`** are for callers that already hold the locks in protocol order: ride activation and ride end, so end-of-ride placement also runs the class check.
- **`resync_slot_mirror(slot)`** is for the seed.
- **Removed raw writers:** `occupy_slot`, `try_occupy_slot`, `free_slot` and `VehicleRepository.update_slot`.
- **`update_vehicle(slot_id=…)` now raises,** so nothing can bypass the helpers.
- **Admin fleet "occupied slots"** now counts the canonical relation, not the mirror.

**Every slot writer now uses the helpers:**
- ride activation and end, including admin recovery;
- `DockService.add_vehicle`: the vehicle is inserted undocked, then `place_vehicle`;
- `seed_dev_data.py`: its docks no longer write the mirror; the scooter is docked with `place_vehicle`, and the mirror is resynced from the canonical relation;
- `cancel_stuck_ride.py`: uses `remove_vehicle`.

### Inventory classes and reclassification ([dock/service.py](../../backend/app/dock/service.py))
- **Dock create** takes `is_demo`. **Vehicle create** takes `is_demo`, which must match the target dock.
- **Dock reclassification** (`PATCH /docks/{id}` with `is_demo`):
  - takes the dock **FOR UPDATE**, which waits for every token request, activation, end and placement holding it FOR SHARE;
  - 409 `DOCK_RECLASSIFY_CONFLICT` if any vehicle is docked there, or any PENDING or ACTIVE ride starts or plans to end there;
  - audited as `DOCK_RECLASSIFIED`.
- **Vehicle reclassification** takes the vehicle FOR UPDATE. It requires the vehicle to be undocked and not in an open ride (else 409 `VEHICLE_RECLASSIFY_CONFLICT`), and is audited.
- **Nothing cascades:** changing a dock's class never changes its vehicles' class, and vice versa.
- **`VehicleStatusUpdate.status`** is now a Literal (AVAILABLE, IN_RIDE or MAINTENANCE); anything else gives 422. An unknown vehicle gives 404 `VEHICLE_NOT_FOUND` (it was `DOCK_NOT_FOUND`).
- **`DockResponse` and `VehicleResponse`** include `is_demo`. The dock router passes an `AuditLogRepository`.

### [scripts/audit_invariants.py](../../backend/scripts/audit_invariants.py) (read-only)
- Runs 15 checks in one `READ ONLY` transaction. They mirror the migration pre-flights, and add runtime checks:
  - each fund against its ledger;
  - slot-mirror drift;
  - a vehicle whose class differs from its dock's;
  - ACTIVE rides of the wrong class;
  - an ACTIVE ride whose vehicle is not `IN_RIDE` or is still docked;
  - an `IN_RIDE` vehicle without an ACTIVE ride;
  - more than one open ride per user.
- Exits with 1 on any finding, and never repairs. It optionally writes JSON.

### Tests
**New [tests/dock/test_inventory_classes.py](../../backend/tests/dock/test_inventory_classes.py) (13 tests):**
- mixed-class placement refused in both directions;
- a matching placement, with `is_demo` exposed on the dock;
- an occupied slot is refused;
- placement uses the canonical relation and corrects a stale mirror in both directions;
- a moved vehicle keeps its class;
- raw slot writes are refused;
- the database rejects a duplicate slot number;
- dock reclassification: refused while docked or with an open ride (via its planned destination), allowed when empty;
- the vehicle reclassification rules;
- vehicle status validation and a 404;
- the mirror stays consistent through a full ride.

**New PostgreSQL [test_invariants_pg.py](../../backend/tests/pg/test_invariants_pg.py) (32 tests):**
- legacy data upgraded to head: the stale mirror is corrected, and all constraints and the index are present;
- a duplicate slot number, or an invalid ride status, aborts pre-flight, and `_0001` to `_0003` roll back together;
- **each of the 15 constraints rejects a violating row**;
- **13 activation-state combinations** (allowed and refused);
- `_0003` downgrade;
- the audit script finds nothing on clean data, and reports drift without repairing it.

**New PostgreSQL [test_reclassification_pg.py](../../backend/tests/pg/test_reclassification_pg.py) (4 tests, races repeated 6 times each):**
- reclassify vs placement, and reclassify vs a token request with that dock as destination. In each round, **exactly one** wins, and the loser fails with the documented error (`DOCK_RECLASSIFY_CONFLICT`, `INVENTORY_CLASS_MISMATCH` or `RIDE_END_DOCK_CLASS_MISMATCH`). The final state is never mixed-class.
- Reclassification is refused while a ride is active from that dock.

**Updated tests:**
- The test builders (`World.dock` and the PostgreSQL `_dock`) create docks and vehicles of the same class.
- The race-test helper that simulates "another request activated the ride" now writes `activation_source` and `started_at`, as a real activation does.
- The NULL-source end test is now two tests: one shows the **database rejects** an ACTIVE ride without a source; the other shows the service never defaults (`fund_for_ride` and the class rule raise).

## Deviations
1. **New ledger source `LEGACY_TOPUP`, set by migration `_0002`.** This is the most important deviation in the step. The plan's decisions contradict each other:
   - Decision 6 makes every legacy ledger row SIMULATED, including legacy `TOPUP` rows (`razorpay:*` and the old free `/wallet/topup`).
   - The `_0003` CHECK requires `TOPUP → REAL`.

   On any real database with legacy top-ups, `_0003` would always abort. The PostgreSQL migration test caught it.

   **Resolution:**
   - `_0002` relabels legacy `TOPUP` rows as `LEGACY_TOPUP`, and prints the count.
   - A new CHECK `ck_wallet_txn_legacy_topup_fund` makes `LEGACY_TOPUP` SIMULATED-only. The application never writes it; it is in `FORBIDDEN_SOURCES`.
   - `TOPUP → REAL` stays strict for all new data.
   - The original source is preserved in the `legacy_backup_wallet_transactions_*` table, and `_0002`'s downgrade reverts the label.

   Neither rule is weakened. `docs/domain/wallet_funds.md` is updated, and the Flutter source enum gains this value in step 9.
2. **Extra pre-flight check:** vehicles docked in a dock of the other class. At cutover everything is `is_demo=false`, so this can only fire on data changed after `_0002`.
3. **The `ck_rides_status` test accepts either constraint name.** An unknown status also fails the activation-state CHECK, so PostgreSQL may report either. The pre-flight test checks `ck_rides_status` by name.
4. **`VEHICLE_NOT_FOUND` replaces `DOCK_NOT_FOUND`** for an unknown vehicle on `PATCH /docks/vehicles/{id}`. Both are 404.
5. **The seed still writes dock and vehicle rows directly** (it is a development-only reset script). Occupancy itself goes through the helpers, as required.
