# Admin API: Stage 1 changes

**Audience:** admin and dashboard clients. All routes require the `ADMIN` role (403 `AUTH_FORBIDDEN` otherwise). This page lists only what changed in Stage 1.

## Docks and vehicles (`/api/v1/docks`)

### POST /docks
Accepts `is_demo` (default `false`). Demo docks hold only demo vehicles and support only simulated rides. The public `GET /docks` and `GET /docks/{id}` include `is_demo`.

### PATCH /docks/{id}: reclassification
Send `{"is_demo": true|false}` to change a dock's class.
- **Allowed only while the dock holds no vehicle** and no PENDING or ACTIVE ride starts or plans to end there. Otherwise 409 `DOCK_RECLASSIFY_CONFLICT`.
- The dock row is locked FOR UPDATE, so in-flight token requests, activations, ends and placements finish first.
- Audited as `DOCK_RECLASSIFIED`. Nothing cascades to vehicles.

**To prepare a Stage 1 demo dock:**
1. Empty the dock.
2. `PATCH {"is_demo": true}`.
3. Add demo vehicles.

### POST /docks/vehicles
Accepts `is_demo` (default `false`), which must equal the target slot's dock class. Otherwise 409 `INVENTORY_CLASS_MISMATCH`. An occupied slot gives 400 `DOCK_SLOT_OCCUPIED`.

### PATCH /docks/vehicles/{id}
- `status` must be `AVAILABLE`, `IN_RIDE` or `MAINTENANCE` (422 otherwise).
- `is_demo` changes only while the vehicle is undocked and not in an open ride (409 `VEHICLE_RECLASSIFY_CONFLICT`). Audited.
- An unknown vehicle gives 404 `VEHICLE_NOT_FOUND`.
- Responses include `is_demo`.

## Wallet adjustments
`POST /wallet/admin/adjust` now requires `fund_type` and `reference_id`. REAL credits are refused in Stage 1. See [wallet.md](wallet.md).

## Revenue (`GET /admin/stats/revenue`, and inside `/admin/stats/dashboard`)
These fields now count the **REAL fund only**, so they are 0 in Stage 1:
- `total_recharged`;
- `total_spent`;
- `total_refunded`;
- `net_platform_balance_held`.

These new fields report demo activity, which is **never revenue**:
- `simulated_credits`;
- `simulated_ride_debits`.

## Fleet stats
`occupied_slots` and `available_slots` are computed from the canonical relation (vehicles holding a slot), not from the `is_occupied` mirror.

## Ride recovery
Admin recovery of an ACTIVE ride uses the same validated path as a user ending a ride: lock order, class rule, fund mapping, free slot and debit.
