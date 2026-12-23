# Payments API (Stage 1)

**Base:** `/api/v1/payments`.
**Stage 1 status:** payments are **simulated**. Simulated credit goes to the SIMULATED fund and is never real money ([wallet_funds.md](../domain/wallet_funds.md)).

## Simulated top-ups
All routes are authenticated. They are available when `PAYMENTS_PROVIDER=simulated`.
- **Outside production:** any user.
- **In production:** only users in `DEMO_USER_ALLOWLIST` (user UUID or E.164 phone).

### POST /payments/simulated/orders → 201
Request: `{"amount_paise": 10000}`. The amount must be a **JSON integer**: `100.0` or `"100"` give 422.

```json
{"order_id": "…", "amount_paise": 10000, "currency": "INR", "provider": "SIMULATED",
 "status": "PENDING", "expires_at": "2026-12-14T09:15:00Z", "credited_at": null}
```

| Error | Status |
|---|---|
| `PAYMENTS_SIMULATION_DISABLED` | 503 |
| `PAYMENTS_SIMULATION_FORBIDDEN` (production, not allowlisted) | 403 |
| `PAYMENT_AMOUNT_INVALID`: not between 1 and `SIMULATED_PAYMENT_MAX_ORDER_PAISE` (default 100000) | 400 |
| `PAYMENT_DAILY_LIMIT_EXCEEDED`: over `SIMULATED_PAYMENT_DAILY_CAP_PAISE` (default 500000) in a rolling 24 h | 409 |

**Daily cap.** The cap counts two kinds of order within the last 24 hours:
- CREDITED orders whose `credited_at` falls in the window;
- PENDING orders that are still unexpired and were created in the window.

Expired orders never count. The check runs under the wallet row lock, so concurrent requests cannot exceed the cap.

### POST /payments/simulated/orders/{id}/confirm → 200
No body. Credits the order to the SIMULATED fund **exactly once**:

```json
{"order": {"…": "…", "status": "CREDITED", "credited_at": "…Z"},
 "wallet": {"…": "same shape as GET /wallet"},
 "simulated": true}
```
- **Repeating the call** returns the same result and writes **no new ledger row**.
- The order's single ledger row is linked through `wallet_transaction_id` (UNIQUE).
- An expired order is set to EXPIRED, and that change persists.

| Error | Status |
|---|---|
| `PAYMENT_ORDER_NOT_FOUND` (missing, or another user's order) | 404 |
| `PAYMENT_ORDER_EXPIRED` | 409 |
| `PAYMENT_ORDER_INVALID_STATE` | 409 |
| `PAYMENTS_SIMULATION_DISABLED` | 503 |
| `PAYMENTS_SIMULATION_FORBIDDEN` | 403 |

### GET /payments/simulated/orders/{id} → 200
Returns the order, for client recovery after a dropped response. Another user's order gives 404.

## Razorpay: retained, disabled
`POST /payments/orders` and `POST /payments/webhook` return **503 `PAYMENTS_PROVIDER_DISABLED`** unless `PAYMENTS_PROVIDER=razorpay`. The config validator refuses that value until the real-payment prerequisites, `RELEASE_STAGE ≥ 3` and an approval ID are all in place, so it is never accepted in this release. The webhook is refused before its body is read.

The retained code is consistent for Stage 3:
- `POST /payments/orders` takes `{"amount_paise": <int>}`.
- The webhook credits `int(payment.amount)` paise to the **REAL** fund (`source=TOPUP`, `reference_id=razorpay:<payment_id>`) through the same REAL-credit gate.

Order reconciliation (PAY-H01) is deferred; see [stage1-deferred.md](../release/stage1-deferred.md).
