"""S-H05: simulated top-up orders (demo credit only)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app.config import settings
from app.models import PaymentOrder, WalletTransaction

ORDERS = "/api/v1/payments/simulated/orders"


async def _create(client, headers, paise=10000):
    return await client.post(ORDERS, headers=headers, json={"amount_paise": paise})


async def _confirm(client, headers, order_id):
    return await client.post(f"{ORDERS}/{order_id}/confirm", headers=headers)


def _past() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)


async def test_create_and_confirm_credits_simulated_fund(client, auth_headers):
    created = await _create(client, auth_headers, 15000)
    assert created.status_code == 201
    order = created.json()["data"]
    assert (order["amount_paise"], order["currency"], order["provider"], order["status"]) == (
        15000, "INR", "SIMULATED", "PENDING")
    assert order["expires_at"].endswith("Z")

    confirmed = await _confirm(client, auth_headers, order["order_id"])
    assert confirmed.status_code == 200
    data = confirmed.json()["data"]
    assert data["simulated"] is True
    assert data["order"]["status"] == "CREDITED" and data["order"]["credited_at"]
    assert (data["wallet"]["real_balance_paise"], data["wallet"]["simulated_balance_paise"]) == (0, 15000)

    fetched = await client.get(f"{ORDERS}/{order['order_id']}", headers=auth_headers)
    assert fetched.json()["data"]["status"] == "CREDITED"


async def test_repeated_confirm_credits_once(client, auth_headers, db_session):
    order_id = (await _create(client, auth_headers, 5000)).json()["data"]["order_id"]
    first = await _confirm(client, auth_headers, order_id)
    second = await _confirm(client, auth_headers, order_id)
    assert first.status_code == second.status_code == 200
    assert first.json()["data"]["wallet"]["simulated_balance_paise"] == 5000
    assert second.json()["data"]["wallet"]["simulated_balance_paise"] == 5000
    rows = (await db_session.execute(select(WalletTransaction))).scalars().all()
    assert len(rows) == 1 and rows[0].source == "SIMULATED_TOPUP" and rows[0].fund_type == "SIMULATED"
    order = await db_session.get(PaymentOrder, uuid.UUID(order_id))
    assert order.wallet_transaction_id == rows[0].id


async def test_other_users_order_is_not_found(client, auth_headers, other_auth_headers):
    order_id = (await _create(client, auth_headers)).json()["data"]["order_id"]
    for resp in (await _confirm(client, other_auth_headers, order_id),
                 await client.get(f"{ORDERS}/{order_id}", headers=other_auth_headers)):
        assert resp.status_code == 404 and resp.json()["error"]["code"] == "PAYMENT_ORDER_NOT_FOUND"
    assert (await _confirm(client, auth_headers, str(uuid.uuid4()))).status_code == 404


async def test_expired_order_is_refused_and_expiry_persists(client, auth_headers, db_session):
    order_id = (await _create(client, auth_headers)).json()["data"]["order_id"]
    await db_session.execute(update(PaymentOrder).values(expires_at=_past()))
    await db_session.commit()
    resp = await _confirm(client, auth_headers, order_id)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "PAYMENT_ORDER_EXPIRED"
    db_session.expire_all()
    order = await db_session.get(PaymentOrder, uuid.UUID(order_id))
    assert order.status == "EXPIRED"  # committed despite the 409 rollback
    assert (await db_session.execute(select(WalletTransaction))).scalars().all() == []
    again = await _confirm(client, auth_headers, order_id)
    assert again.status_code == 409


@pytest.mark.parametrize("paise", [0, -100, 100_001])
async def test_amount_outside_limits(client, auth_headers, paise):
    resp = await _create(client, auth_headers, paise)
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "PAYMENT_AMOUNT_INVALID"


@pytest.mark.parametrize("bad", [100.0, "100", None])
async def test_amount_must_be_an_integer(client, auth_headers, bad):
    resp = await client.post(ORDERS, headers=auth_headers, json={"amount_paise": bad})
    assert resp.status_code == 422


async def test_daily_cap_counts_credited_and_live_pending_only(client, auth_headers, db_session, monkeypatch):
    monkeypatch.setattr(settings, "SIMULATED_PAYMENT_DAILY_CAP_PAISE", 30000)
    credited = (await _create(client, auth_headers, 10000)).json()["data"]["order_id"]
    await _confirm(client, auth_headers, credited)
    assert (await _create(client, auth_headers, 10000)).status_code == 201  # live PENDING: counted
    over = await _create(client, auth_headers, 10001)
    assert over.status_code == 409 and over.json()["error"]["code"] == "PAYMENT_DAILY_LIMIT_EXCEEDED"
    # Expire the pending order: it stops counting.
    await db_session.execute(
        update(PaymentOrder).where(PaymentOrder.status == "PENDING").values(expires_at=_past()))
    await db_session.commit()
    assert (await _create(client, auth_headers, 20000)).status_code == 201


async def test_production_requires_allowlist(client, auth_headers, monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "DEMO_USER_ALLOWLIST", "")
    resp = await _create(client, auth_headers)
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "PAYMENTS_SIMULATION_FORBIDDEN"
    monkeypatch.setattr(settings, "DEMO_USER_ALLOWLIST", "+919876543210")  # the test user's phone
    assert (await _create(client, auth_headers)).status_code == 201
    me = (await client.get("/api/v1/auth/me", headers=auth_headers)).json()["data"]["id"]
    monkeypatch.setattr(settings, "DEMO_USER_ALLOWLIST", me)
    assert (await _create(client, auth_headers)).status_code == 201


async def test_disabled_provider(client, auth_headers, monkeypatch):
    order_id = (await _create(client, auth_headers)).json()["data"]["order_id"]
    monkeypatch.setattr(settings, "PAYMENTS_PROVIDER", "disabled")
    for resp in (await _create(client, auth_headers), await _confirm(client, auth_headers, order_id)):
        assert resp.status_code == 503 and resp.json()["error"]["code"] == "PAYMENTS_SIMULATION_DISABLED"


async def test_requires_auth(client):
    assert (await client.post(ORDERS, json={"amount_paise": 100})).status_code == 401


async def test_revenue_excludes_simulated_credit(client, auth_headers, admin_headers):
    order_id = (await _create(client, auth_headers, 40000)).json()["data"]["order_id"]
    await _confirm(client, auth_headers, order_id)
    resp = await client.get("/api/v1/admin/stats/revenue", headers=admin_headers)
    data = resp.json()["data"]
    assert float(data["total_recharged"]) == 0.0
    assert float(data["simulated_credits"]) == 400.0
