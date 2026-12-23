# ADR-004: Stage 1 simulation, isolated funds, and correctness boundaries

**Status:** Accepted (Stage 1, revision 3 of the production plan)
**Date:** 2026-12-14
**Audience:** backend engineers and reviewers

## Context
Stage 1 ships software only:
- Physical docks are disabled.
- Per-dock authentication does not exist yet.
- Payments are simulated.

Real hardware and real payments must not be enabled by configuration alone, and simulated money must never mix with real money.

## Decisions

### 1. Capabilities are gated on implemented prerequisites, not on stage numbers
- Real hardware and real payments each need three things:
  - the prerequisites recorded in `app/core/capabilities.py` as implemented (each with its own test module);
  - the release stage;
  - an approval ID.
- `IMPLEMENTED_PREREQUISITES` is empty in Stage 1, so the config validator refuses `PAYMENTS_PROVIDER=razorpay` everywhere, and `HARDWARE_ENABLED` in staging and production.
- The hardware routes answer 503 before the request body is read: a pure ASGI middleware, backed by a route dependency.

### 2. Two isolated funds with no fallback
- Wallets hold `real_balance_paise` and `simulated_balance_paise`. Every ledger row carries `fund_type`.
- A debit names one fund and fails if that fund is short.
- A ride's fund comes from its `activation_source`, in the single map `RIDE_FUND_BY_ACTIVATION_SOURCE` in `ride/service.py`:
  - SIMULATED → SIMULATED;
  - HARDWARE → REAL;
  - LEGACY → SIMULATED.

  An unmapped value raises `RideFundUnresolvedError` (500). There is no default.
- End docks must match the activation class:
  - demo docks only for SIMULATED;
  - real docks only for HARDWARE;
  - the vehicle's class for LEGACY.
- All pre-Stage-1 money became SIMULATED, because its origin is unverified.

**Consequence.** HARDWARE rides can only be paid from REAL, and REAL stays 0 until Stage 3. A Stage 2 hardware pilot therefore needs a funding decision. That is deferred and tracked in `docs/release/stage1-deferred.md`; fund isolation is not relaxed to work around it.

### 3. Ride activation is simulated at demo docks
- `POST /rides/{id}/simulate-unlock` is owner-only. It is gated by `DOCK_SIMULATOR_ENABLED`, the demo policy (the production allowlist) and a demo origin dock.
- It records `activation_source=SIMULATED` and never claims a physical unlock. The notification text says "simulated, no physical unlock".
- The token response's `unlock_mode` tells the client which path applies. If none does, no PENDING ride is created.

### 4. Redis is a fast filter, and the database is the correctness boundary
- **Before:** ride-token replay protection relied on a Redis `SETNX` taken *before* the database check, and never released. A Redis outage failed the request, and a failure after the key was taken burned the token.
- **Now:**
  - The `SETNX` still runs first, as a cheap filter against obvious replays.
  - A `RedisError` is logged and the request **continues**.
  - The authoritative check is the database compare-and-set: `UPDATE rides … WHERE id = :id AND status = 'PENDING' AND ride_token_jti = :jti AND start_dock_id = :dock`, run under the row lock order. Only one transaction can win it.
  - If anything fails after the key was taken, the key is deleted in `finally`, so a legitimate retry is not rejected as a replay.
- **Tests:** Redis down still gives exactly one activation, a failure releases the key, and concurrent confirms with no Redis at all give one activation (PostgreSQL).

### 5. Global row-lock order
**dock → ride → vehicle → slot → payment_order → wallet.** Locks are taken in this order, never upgraded, and refresh tokens are an independent domain.

| Operation | Lock sequence |
|---|---|
| Token request | origin (and destination) dock S, then insert; the partial unique index serialises per user |
| Activation | dock S → ride U → vehicle U-SKIP (class-filtered) → slot U → CAS → mirror |
| End and admin recovery | end dock S → ride U → vehicle U → free slot U-SKIP (canonical: no vehicle has that `slot_id`) → wallet U |

Every read, class check and fund check happens **before** the first write.

### 6. Errors propagate, and writes that must survive are committed explicitly
- Routes that change money or ride state no longer catch `AppException`. The exception propagates, `get_db()` rolls back, and the global handler returns the same envelope.
- **Before:** catching it let `get_db()` commit partial writes.
- The writes that must survive an error are committed explicitly before raising, each with a comment in the code:
  - a ride cancelled because no vehicle was available;
  - a simulated order that expired;
  - the audit row for a refused REAL credit;
  - a stale ride token expired by simulate-unlock;
  - refresh-family revocation (step 6).
- Notifications are sent only after the state change is committed.

### 7. Refresh rotation is atomic, with a narrow reuse grace window
`RefreshTokenRepository.consume()` is a single statement:

```sql
UPDATE refresh_tokens SET revoked = true, rotated_at = :now
WHERE token_hash = :h AND revoked = false AND expires_at > :now
  AND (device_id IS NULL OR device_id = :device)
RETURNING *
```

It can succeed only once per token, so a token **never rotates twice**, whatever the concurrency. When the statement matches no row, the stored token is classified:

| Case | Result |
|---|---|
| Not found | `AUTH_REFRESH_INVALID` |
| Bound token, no `X-Device-Id` | `AUTH_REFRESH_INVALID`; the family is **not** revoked, so a header-less request cannot log the user out |
| Wrong device | Family revoked (committed explicitly), `AUTH_REFRESH_REUSE` |
| Unrevoked but expired | `AUTH_REFRESH_EXPIRED` |
| Rotated ≤ `REFRESH_REUSE_GRACE_SECONDS` ago, same device | `AUTH_REFRESH_REUSE` **without** family revocation |
| Any other revoked token | Family revoked, `AUTH_REFRESH_REUSE` |

**Grace window trade-off** (default 10 s; `0` disables it):
- **What it does.** It only skips *family revocation*, for a same-device replay arriving just after a successful rotation. Without it, a client's own concurrent refreshes (several requests getting a 401 at once) would log the legitimate session out.
- **What it never does.** It never allows a second rotation and never issues tokens.
- **The cost.** A thief replaying a stolen token *from the same device ID* within 10 s of the victim's rotation gets a 401 without triggering family revocation. They still receive no tokens.
- **Client side.** The Flutter interceptor makes refresh single-flight (step 8), so this window is rarely exercised.

### 8. Legacy top-ups become `LEGACY_TOPUP` (deviation from the plan)
**Status:** Approved by the project owner on 2026-12-15. The implementation in migrations `_0002` and `_0003` stands as is.

**The conflict.** Two decisions in the production plan contradict each other:
- every pre-Stage-1 ledger row becomes SIMULATED, because its origin is unverified. This includes rows with `source = 'TOPUP'`, from the old free `/wallet/topup` and from `razorpay:*` webhooks;
- `source = 'TOPUP'` must mean REAL money, enforced by the CHECK `ck_wallet_txn_topup_fund` in migration `_0003`.

On any database that holds legacy top-ups, `_0003` would therefore always abort. The PostgreSQL migration test caught this.

**Decision.** Keep both rules strict, and give the historical rows their own source:
- `_0002` relabels every pre-existing `TOPUP` row as `LEGACY_TOPUP` and marks it SIMULATED. It prints the count. Amounts, balances and references are unchanged.
- A new CHECK, `ck_wallet_txn_legacy_topup_fund`, makes `LEGACY_TOPUP` SIMULATED-only. The application never writes this source: it is in `FORBIDDEN_SOURCES`.
- `TOPUP → REAL` stays strict for every new row. In Stage 1 no `TOPUP` row can be written at all.
- The original source is preserved: `_0002` copies `wallet_transactions` to `legacy_backup_wallet_transactions_<UTC ts>` **before** relabelling, so the backup still says `TOPUP`. Stage 1 never alters or drops the backup tables, and operators must not change them.
- `_0002`'s downgrade (development and test only) restores the label.

**Rejected alternatives:**
- **Weakening `ck_wallet_txn_topup_fund`**, for example to allow SIMULATED TOPUP rows created before a cut-off date. TOPUP would no longer reliably mean real money, and every revenue query would need the cut-off.
- **Marking legacy top-ups REAL.** That credit was never reconciled against orders (see *Inferring REAL* below).
- **Rewriting the backup tables to match.** They exist as untouched evidence of the pre-upgrade state.

**Consequence.** Clients and reports must accept `LEGACY_TOPUP` as a ledger source. The API docs and the Flutter source enum include it. The operator check after the upgrade is in `docs/deployment/production.md` §13.

## Alternatives rejected
- **A REAL→SIMULATED fallback, or "spend from either"**: rejected. It would let demo credit pay for real rides, and real money pay for demo rides.
- **Making Redis mandatory and failing closed when it is down**: rejected. It turns a Redis outage into a ride outage without adding correctness, because the database CAS already guarantees one activation.
- **Inferring REAL from `razorpay:*` references**: rejected. Those credits were never reconciled against orders.

## Consequences
- Stage 1 production rides happen only at `is_demo` docks with demo vehicles.
- Operators reclassify docks while they are empty, using the admin PATCH (step 7).
- The Flutter app must handle `unlock_mode=SIMULATED` (step 9).
