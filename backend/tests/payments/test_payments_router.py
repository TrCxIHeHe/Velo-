"""Razorpay routes: disabled in Stage 1 (503), retained for Stage 3."""
import hashlib
import hmac
import json

import pytest

from app.main import app
from app.payments.gateway import RazorpayGateway, get_razorpay_gateway

WEBHOOK_SECRET = "whsec_router_test"


@pytest.fixture
def fake_gateway():
    gateway = RazorpayGateway(key_id="", key_secret="", webhook_secret=WEBHOOK_SECRET)
    app.dependency_overrides[get_razorpay_gateway] = lambda: gateway
    yield gateway
    app.dependency_overrides.pop(get_razorpay_gateway, None)


def _signed(payload: dict) -> tuple[bytes, str]:
    body = json.dumps(payload).encode("utf-8")
    return body, hmac.new(WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()


# ── Stage 1: provider disabled ───────────────────────────────────────────────
async def test_create_order_disabled_in_stage1(client, auth_headers, fake_gateway):
    resp = await client.post("/api/v1/payments/orders", json={"amount_paise": 10000}, headers=auth_headers)
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "PAYMENTS_PROVIDER_DISABLED"


async def test_webhook_disabled_in_stage1_even_with_valid_signature(client, auth_headers, fake_gateway):
    me = (await client.get("/api/v1/auth/me", headers=auth_headers)).json()["data"]["id"]
    body, signature = _signed({"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": "pay_stage1", "amount": 30000, "notes": {"user_id": me}}}}})
    resp = await client.post("/api/v1/payments/webhook", content=body, headers={"X-Razorpay-Signature": signature})
    assert resp.status_code == 503 and resp.json()["error"]["code"] == "PAYMENTS_PROVIDER_DISABLED"
    assert (await client.get("/api/v1/wallet", headers=auth_headers)).json()["data"]["balance_paise"] == 0


# ── Stage 3 behaviour (retained code) ────────────────────────────────────────
async def test_create_order_requires_auth(client, fake_gateway, razorpay_enabled):
    resp = await client.post("/api/v1/payments/orders", json={"amount_paise": 10000})
    assert resp.status_code == 401


async def test_create_order_rejects_rupee_floats(client, auth_headers, fake_gateway, razorpay_enabled):
    resp = await client.post("/api/v1/payments/orders", json={"amount_paise": 100.5}, headers=auth_headers)
    assert resp.status_code == 422


async def test_create_order_without_keys_returns_503(client, auth_headers, fake_gateway, razorpay_enabled):
    resp = await client.post("/api/v1/payments/orders", json={"amount_paise": 10000}, headers=auth_headers)
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "PAYMENT_GATEWAY_NOT_CONFIGURED"


async def test_webhook_with_bad_signature_returns_400(client, fake_gateway, razorpay_enabled):
    resp = await client.post(
        "/api/v1/payments/webhook",
        content=b'{"event": "payment.captured"}',
        headers={"X-Razorpay-Signature": "garbage"},
    )
    assert resp.status_code == 400


async def test_webhook_credits_real_fund_end_to_end(client, auth_headers, fake_gateway, razorpay_enabled):
    me = (await client.get("/api/v1/auth/me", headers=auth_headers)).json()["data"]["id"]
    body, signature = _signed({"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": "pay_router_test_1", "amount": 30000, "notes": {"user_id": me}}}}})
    resp = await client.post("/api/v1/payments/webhook", content=body, headers={"X-Razorpay-Signature": signature})
    assert resp.status_code == 200
    wallet = (await client.get("/api/v1/wallet", headers=auth_headers)).json()["data"]
    assert wallet["balance"] == 300.0
    assert (wallet["real_balance_paise"], wallet["simulated_balance_paise"]) == (30000, 0)
