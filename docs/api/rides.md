# Rides API (Stage 1)

**Base:** `/api/v1/rides`. Routes are authenticated with a user token, except `POST /rides/confirm`, which is signed by the dock device (Stage 2, see [dock-devices.md](dock-devices.md)).
**State model:** [ride_state_machine.md](../domain/ride_state_machine.md), Stage 1 section. **Decisions:** [ADR-004](../decisions/ADR-004-stage1-simulation-and-funds.md).

## Ride objects
Ride objects now include these fields:
- **`fare_paise`**: the authoritative fare. `fare_amount` (rupees) is derived from it.
- **`accepted_fare_paise`**.
- **`activation_source`**: `SIMULATED`, `HARDWARE` or `LEGACY`; null until the ride is activated.

## POST /rides/token → 201
Request: `{"dock_id": "…", "destination_dock_id": "…"}`. The destination is optional; when given, the quote is persisted.

```json
{"ride_token": "rt2_…", "ride_id": "…", "expires_in_seconds": 60, "unlock_mode": "SIMULATED"}
```

**`unlock_mode`** says how the ride can be activated:
- **`SIMULATED`:** the origin is a demo dock and the dock simulator is on. The **owner** calls `POST /rides/{id}/simulate-unlock`, and no QR is needed.
- **`HARDWARE`:** the dock scans the QR. This requires `HARDWARE_ENABLED`, which staging and production refuse in this release.

| Error | Status |
|---|---|
| `RIDE_UNLOCK_UNAVAILABLE`: no unlock path for this dock; no ride is created | 503 |
| `RIDE_SIMULATION_FORBIDDEN`: production, not allowlisted | 403 |
| `RIDE_END_DOCK_CLASS_MISMATCH`: destination class differs from the origin's | 409 |
| `WALLET_INSUFFICIENT_BALANCE`: the **fund implied by `unlock_mode`** is below the minimum ride balance | 400 |
| `RIDE_ALREADY_ACTIVE` | 409 |
| `VEHICLE_UNAVAILABLE` | 409 |
| `DOCK_NOT_FOUND` | 404 |

## POST /rides/{ride_id}/simulate-unlock → 200 (new)
Owner only, no body. Activates a PENDING ride at a **demo** dock. Returns the ride with `"activation_source": "SIMULATED"`. **No physical unlock happens.**

| Error | Status |
|---|---|
| `RIDE_SIMULATOR_DISABLED` (`DOCK_SIMULATOR_ENABLED=false`) | 503 |
| `RIDE_SIMULATION_FORBIDDEN` (production allowlist) | 403 |
| `RIDE_FORBIDDEN` (not the owner) | 403 |
| `RIDE_DOCK_NOT_DEMO` | 409 |
| `RIDE_INVALID_STATE`: not PENDING, or the token has expired (the expiry persists) | 409 |
| `VEHICLE_UNAVAILABLE`: the ride becomes CANCELLED, and that persists | 409 |

## POST /rides/confirm (dock hardware)
Returns **503 `HARDWARE_DISABLED` before the request body is read**: an ASGI middleware answers without consuming the body. This applies whenever `HARDWARE_ENABLED` is false, which is always in Stage 1 deployments.

When hardware is enabled (development and test only in this release), the request must be signed by a registered, active dock device (HW-H01). The body's `dock_id` must equal that device's registered dock, otherwise 403 `DEVICE_DOCK_MISMATCH`. Authentication errors are listed in [dock-devices.md](dock-devices.md). A demo dock gives 409 `RIDE_DOCK_IS_DEMO`. The token's database compare-and-set guarantees a single activation, with or without Redis. `POST /docks/{id}/scan` is gated the same way.

## POST /rides/{ride_id}/end → 200
Request: `{"dock_id": "…"}`. The fare is debited from the **one fund mapped from `activation_source`**: SIMULATED → SIMULATED, HARDWARE → REAL, LEGACY → SIMULATED. There is no fallback.

Every check runs before the first write:
- the end-dock class;
- the planned destination;
- the fare;
- a free slot;
- the currency;
- the fund-specific balance.

Insufficient funds leave the ride ACTIVE. Repeating a successful end at the same dock returns the ride without charging again.

| Error | Status |
|---|---|
| `RIDE_END_DOCK_CLASS_MISMATCH`: SIMULATED rides end at demo docks only; HARDWARE at real docks only; LEGACY at the vehicle's class | 409 |
| `WALLET_INSUFFICIENT_BALANCE` | 400 |
| `DOCK_FULL` | 400 |
| `FARE_NOT_CONFIGURED` | 409 |
| `RIDE_FUND_UNRESOLVED` (data error, logged) | 500 |

## GET /rides/{ride_id}/fare-estimate and GET /rides/fare-quote
The quote adds these fields:
- **`fare_paise`**;
- **`funding_fund_type`**: `SIMULATED` or `REAL`;
- **`wallet_balance_paise`**: the balance of **that fund**.

`sufficient_balance` compares the fare with that fund only. `wallet_balance` keeps its meaning: the aggregate in rupees, for display. A destination of the wrong class gives 409 `RIDE_END_DOCK_CLASS_MISMATCH`.

## Other routes
- `POST /rides/{id}/quote` (accept a replacement destination) enforces the same class rule.
- `POST /rides/{id}/cancel`, `GET /rides/active`, `GET /rides` (`limit` between 1 and 100) and `GET /rides/{id}` are unchanged.
- Errors on every ride route propagate to the standard envelope, and the transaction rolls back.
