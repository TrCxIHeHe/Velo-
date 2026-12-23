# Stage 1: deferred items

**Audience:** the team planning Stage 2 and Stage 3.
Everything below is knowingly **not** in Stage 1. Each item is safe to defer because Stage 1 ships with hardware disabled, payments simulated, and REAL money at zero.

## Needs a decision before Stage 2
- **Stage 2 funding gap (APPROVAL NEEDED).**
  - HARDWARE-activated rides can only be paid from the REAL fund, and REAL stays 0 until real payments are enabled (Stage 3). A Stage 2 hardware pilot therefore cannot be paid for under the current rules.
  - Options include a REAL-funding path earlier than Stage 3, or a pilot policy such as zero-fare pilot docks.
  - **Fund isolation must not be relaxed** to solve this: no fallback from REAL to SIMULATED.
  - Owner: `____`. Decision due before any hardware is enabled.

## Hardware (prerequisites in `app/core/capabilities.py`)
`HARDWARE_ENABLED` is refused in staging and production until **all** of these are implemented, each with its own `tests/capabilities/test_<name>.py`, and the stage and approval gates are met:

| Review item | Code prerequisite |
|---|---|
| HW-H01 to HW-H06 (as listed in the source review) | `per_dock_auth`: each dock authenticates its requests |
| | `credential_provisioning`: per-dock credentials issued and rotated |
| | `dock_identity_binding`: a request can act only for its own dock |
| | `authenticated_camera_scan`: `/docks/{id}/scan` authenticated |
| | `firmware_integration_tests`: firmware ↔ backend tests in CI |

**Stage 2 update:** HW-H01 to HW-H03 implement `per_dock_auth`, `credential_provisioning`, `dock_identity_binding` and `authenticated_camera_scan`. `firmware_integration_tests` remains. See [stage2-hw-h01-h03.md](stage2-hw-h01-h03.md).

Also:
- `dock_vision/router.py` keeps one inner `except AppException` that records scan outcomes. Revisit it when the scan route is enabled.
- The uncommitted change in `firmware/esp32_s3/s3_gateway/s3_gateway.ino` was left untouched, as instructed.

## Real payments (Stage 3)
`PAYMENTS_PROVIDER=razorpay` is refused until all of these are implemented:
- `payment_order_persistence`;
- `order_reconciliation` (**PAY-H01**): match order ID, user, amount and currency against the webhook;
- `webhook_verification`;
- `duplicate_event_handling` (**PAY-H02**);
- `real_payment_pg_tests`.

Also:
- The Flutter `razorpay_flutter` dependency is still in `pubspec.yaml` but unused by app code. Remove it, or rebuild the flow, in Stage 3.
- **Refunds:** no feature exists. The future rule is in `docs/domain/wallet_funds.md`.

## Money
- **The contract migration** that drops the legacy Float columns. Specified in [deferred-contract-migration.md](deferred-contract-migration.md). It waits for production reconciliation sign-off.
- **The `legacy_backup_*` tables** are kept by Stage 1. Export them off the server, then decide on retention.

## Security and dependency hygiene (Medium)
- **pip-audit** (step 10) reports advisories, each fixed in a newer release except `ecdsa`, where pip-audit lists no fix:

  | Package | Version | Advisories | Pulled in by |
  |---|---|---|---|
  | `pillow` | 10.4.0 | 53 | direct |
  | `pyasn1` | 0.4.8 | 8 | via `python-jose` |
  | `starlette` | 0.47.3 | 6 | via `fastapi` |
  | `orjson` | 3.11.9 | 3 | direct |
  | `python-jose` | 3.4.0 | 1 | direct |
  | `ecdsa` | 0.19.2 | 1 | via `python-jose` |

  Plan a dependency upgrade, including replacing `python-jose` (for example with `PyJWT`) and upgrading FastAPI/Starlette, with its own test run.
- **Firebase client API keys** appear in the history report (`gcp-api-key`). They are public by design; restrict them in Google Cloud (see the checklist).
- **The app still serves `/openapi.json` in production.** Caddy blocks it at the edge. Also set `openapi_url=None` in the app when `ENVIRONMENT=production`.
- **Ruff baseline: 85 findings remain** (from 120). The CI ratchet prevents new ones; fix the rest incrementally.
- **Unbound refresh tokens** (issued without `X-Device-Id`) also get the 10 s reuse grace window. Consider requiring the header once all clients send it.

## Operations
- **Uvicorn runs a single worker process** in the production compose. Scale it deliberately, after load testing.
- **Monitoring and alerting** are out of scope for Stage 1: 5xx rates, `RIDE_FUND_UNRESOLVED`, reconciliation drift, and scheduled runs of `audit_invariants.py`.
- **The development seed** writes dock and vehicle rows directly. Occupancy goes through the slot helpers, and the script refuses staging and production.

## Verification not yet done
- **A real GitHub Actions run** of the new workflow.
- **Building and starting the production image**, `caddy validate`, and TLS issuance (production.md §10).
- **A device test of the Flutter app**, especially the QR screen's simulated path, which has no widget test.
- **A rehearsal of migrations `_0002` and `_0003`** on a copy of real production data.
