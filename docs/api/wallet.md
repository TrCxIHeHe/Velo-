# Wallet API (Stage 1)

**Base:** `/api/v1/wallet`. All routes need `Authorization: Bearer <access_token>`.
**Envelopes and status codes:** see [common.md](common.md). Fund rules: [wallet_funds.md](../domain/wallet_funds.md).

Money is integer **paise**. The rupee fields (`balance`, `amount`, `balance_after`) are kept for existing clients and derived from paise, with at most 2 decimals.

## GET /wallet
Returns the caller's wallet, creating it at zero/zero on first access.

```json
{"success": true, "data": {
  "id": "…", "user_id": "…",
  "balance": 150.0, "balance_paise": 15000,
  "real_balance_paise": 0, "simulated_balance_paise": 15000,
  "currency": "INR", "updated_at": "2026-12-14T09:00:00Z"
}}
```
- **`balance` and `balance_paise`** are the aggregate: display only, never spendable as a whole.
- **`real_balance_paise`** is real money. It is always 0 in Stage 1.
- **`simulated_balance_paise`** is demo credit, never real money.

## GET /wallet/transactions?skip=0&limit=20
`skip` must be ≥ 0, and `limit` between 1 and 100. Items are newest first.

```json
{"items": [{
  "id": "…", "type": "CREDIT", "source": "SIMULATED_TOPUP", "fund_type": "SIMULATED",
  "amount": 100.0, "amount_paise": 10000,
  "balance_after": 150.0, "balance_after_paise": 15000,
  "fund_balance_after_paise": 15000,
  "reference_id": "simulated-order:…", "note": "…", "created_at": "…Z"
}], "total": 1}
```
- `balance_after` and `balance_after_paise` are the **aggregate** after the row.
- `fund_balance_after_paise` is the moved fund after the row.
- `source` is one of `TOPUP`, `SIMULATED_TOPUP`, `RIDE_FARE`, `REFUND`, `ADMIN_ADJUSTMENT`, `LEGACY_OPENING_BALANCE` or `LEGACY_TOPUP`.

## POST /wallet/topup: removed (BREAKING, intentional)
Always returns **410**, and the request body is ignored:

```json
{"success": false, "error": {"code": "WALLET_TOPUP_DISABLED",
  "message": "Direct top-up is disabled. Use /api/v1/payments/simulated/orders."}}
```
It credited any amount the client asked for, so it was disabled immediately under the "disabled for security" exception in [common.md](common.md). Use [simulated payments](payments.md) instead.

## POST /wallet/admin/adjust (ADMIN; BREAKING for admin clients)
```json
{"user_id": "…", "fund_type": "SIMULATED", "amount_paise": 5000,
 "reference_id": "adj-2026-12-14-001", "note": "goodwill"}
```
- **`fund_type`** (`REAL` or `SIMULATED`) and **`reference_id`** are **required**.
- Give **exactly one** amount:
  - `amount_paise`: a signed integer;
  - `amount`: signed rupees with at most 2 decimals.

  Floats in `amount_paise`, more than 2 decimals, both fields or neither all return 422.
- A positive amount credits and a negative amount debits. A fund never goes below 0.

| Error | Status |
|---|---|
| `VALIDATION_ERROR` | 422 |
| `WALLET_REAL_FUNDS_DISABLED`: any REAL credit in Stage 1. The attempt is audited, and the audit row is committed. | 409 |
| `WALLET_INSUFFICIENT_BALANCE` | 400 |
| `WALLET_DUPLICATE_REFERENCE` | 409 |
| `WALLET_INVALID_AMOUNT` | 400 |
| `AUTH_FORBIDDEN` | 403 |
