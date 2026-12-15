"""Router-level tests for the wallet module (S-H05)."""
import uuid

from sqlalchemy import select

from app.models import AuditLog, WalletTransaction


async def test_wallet_requires_auth(client):
    resp = await client.get("/api/v1/wallet")
    assert resp.status_code == 401
    assert resp.json()["success"] is False


async def test_get_wallet_returns_split_balances(client, auth_headers):
    resp = await client.get("/api/v1/wallet", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["balance"] == 0.0 and data["balance_paise"] == 0
    assert data["real_balance_paise"] == 0 and data["simulated_balance_paise"] == 0
    assert data["currency"] == "INR"


async def test_topup_is_gone_and_changes_nothing(client, auth_headers, db_session):
    resp = await client.post(
        "/api/v1/wallet/topup", headers=auth_headers, json={"amount": 500, "reference_id": "x"}
    )
    assert resp.status_code == 410
    assert resp.json() == {
        "success": False,
        "error": {
            "code": "WALLET_TOPUP_DISABLED",
            "message": "Direct top-up is disabled. Use /api/v1/payments/simulated/orders.",
        },
    }
    assert (await db_session.execute(select(WalletTransaction))).scalars().all() == []
    assert (await client.get("/api/v1/wallet", headers=auth_headers)).json()["data"]["balance_paise"] == 0


async def test_topup_requires_auth(client):
    assert (await client.post("/api/v1/wallet/topup", json={})).status_code == 401


async def test_transactions_list_shows_paise_and_fund(client, auth_headers):
    order = await client.post("/api/v1/payments/simulated/orders", headers=auth_headers,
                              json={"amount_paise": 25050})
    await client.post(f"/api/v1/payments/simulated/orders/{order.json()['data']['order_id']}/confirm",
                      headers=auth_headers)
    resp = await client.get("/api/v1/wallet/transactions", headers=auth_headers)
    data = resp.json()["data"]
    assert data["total"] == 1
    item = data["items"][0]
    assert (item["amount"], item["amount_paise"]) == (250.5, 25050)
    assert (item["balance_after"], item["balance_after_paise"]) == (250.5, 25050)
    assert item["fund_type"] == "SIMULATED" and item["source"] == "SIMULATED_TOPUP"
    assert item["fund_balance_after_paise"] == 25050


async def test_transactions_limit_is_bounded(client, auth_headers):
    resp = await client.get("/api/v1/wallet/transactions?limit=1000", headers=auth_headers)
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "VALIDATION_ERROR"


# ── Admin adjust ──────────────────────────────────────────────────────────────
async def _me(client, headers) -> str:
    return (await client.get("/api/v1/auth/me", headers=headers)).json()["data"]["id"]


async def test_admin_adjust_requires_admin_role(client, auth_headers):
    resp = await client.post(
        "/api/v1/wallet/admin/adjust", headers=auth_headers,
        json={"user_id": str(uuid.uuid4()), "fund_type": "SIMULATED", "amount_paise": 50, "reference_id": "r"},
    )
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "AUTH_FORBIDDEN"


async def test_admin_adjust_requires_fund_type_and_reference(client, admin_headers):
    base = {"user_id": str(uuid.uuid4()), "amount_paise": 50}
    for body in (base | {"reference_id": "r"}, base | {"fund_type": "SIMULATED"}):
        resp = await client.post("/api/v1/wallet/admin/adjust", headers=admin_headers, json=body)
        assert resp.status_code == 422 and resp.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_admin_adjust_amount_forms(client, auth_headers, admin_headers):
    user_id = await _me(client, auth_headers)
    ok = await client.post("/api/v1/wallet/admin/adjust", headers=admin_headers, json={
        "user_id": user_id, "fund_type": "SIMULATED", "amount": "10.50", "reference_id": "adj-a"})
    assert ok.status_code == 200 and ok.json()["data"]["simulated_balance_paise"] == 1050
    ok = await client.post("/api/v1/wallet/admin/adjust", headers=admin_headers, json={
        "user_id": user_id, "fund_type": "SIMULATED", "amount_paise": -50, "reference_id": "adj-b"})
    assert ok.json()["data"]["simulated_balance_paise"] == 1000
    for bad in (
        {"amount": "1.005"},                       # more than 2 decimal places
        {"amount_paise": 10.0},                    # float, not int
        {"amount": "1.00", "amount_paise": 100},   # both
        {},                                        # neither
    ):
        resp = await client.post("/api/v1/wallet/admin/adjust", headers=admin_headers, json={
            "user_id": user_id, "fund_type": "SIMULATED", "reference_id": f"bad-{uuid.uuid4()}"} | bad)
        assert resp.status_code == 422, bad


async def test_admin_real_adjust_refused_and_audited(client, auth_headers, admin_headers, db_session):
    user_id = await _me(client, auth_headers)
    resp = await client.post("/api/v1/wallet/admin/adjust", headers=admin_headers, json={
        "user_id": user_id, "fund_type": "REAL", "amount_paise": 5000, "reference_id": "real-1"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "WALLET_REAL_FUNDS_DISABLED"
    denied = (await db_session.execute(
        select(AuditLog).where(AuditLog.action == "WALLET_REAL_CREDIT_DENIED"))).scalars().all()
    assert len(denied) == 1
    wallet = (await client.get("/api/v1/wallet", headers=auth_headers)).json()["data"]
    assert wallet["real_balance_paise"] == 0


async def test_failed_admin_debit_rolls_back_everything(client, auth_headers, admin_headers, db_session):
    """Routes no longer swallow errors: an insufficient debit rolls back."""
    user_id = await _me(client, auth_headers)
    resp = await client.post("/api/v1/wallet/admin/adjust", headers=admin_headers, json={
        "user_id": user_id, "fund_type": "SIMULATED", "amount_paise": -100, "reference_id": "neg"})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "WALLET_INSUFFICIENT_BALANCE"
    assert (await db_session.execute(select(WalletTransaction))).scalars().all() == []
