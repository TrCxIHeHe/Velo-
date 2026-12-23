"""Capability ``per_dock_auth`` (HW-H01): every hardware request is signed by
a registered device key, fresh, single-use and bound to method, path and body.

Exercised through the real routes (POST /docks/{id}/scan and
POST /rides/confirm). Contract: docs/hardware/device-identity-and-auth.md.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from redis.exceptions import RedisError
from sqlalchemy import select

from app.config import settings
from app.devices import auth as device_auth
from app.devices.auth import canonical_request
from app.devices.signing import sign_request
from app.main import app
from app.models import AuditLog
from tests.devices.support import (
    create_device,
    create_dock,
    new_key,
    post_confirm,
    post_scan,
    scan_path,
)
from tests.dock.qr_frames import frame_without_qr

pytestmark = pytest.mark.usefixtures("hardware_enabled")

VECTOR = Path(__file__).resolve().parents[3] / "firmware" / "tests" / "vectors" / "canonical_request_v1.txt"
FRAME = frame_without_qr(seed=7)  # valid JPEG, no QR: success of auth == 422 QR_NOT_FOUND


@pytest_asyncio.fixture
async def device(db_session):
    return await create_device(db_session, await create_dock(db_session))


def _passed_auth(resp) -> bool:
    return resp.status_code == 422 and resp.json()["error"]["code"] == "DOCK_SCAN_QR_NOT_FOUND"


def _auth_error(resp, code="DEVICE_AUTH_INVALID", status=401):
    assert resp.status_code == status, resp.text
    assert resp.json() == {
        "success": False,
        "error": {"code": code, "message": resp.json()["error"]["message"]},
    }


# ── Contract ─────────────────────────────────────────────────────────────────

def test_canonical_request_matches_shared_firmware_vector():
    fields = {}
    for line in VECTOR.read_text(encoding="ascii").splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            fields[key] = value
    built = canonical_request(
        fields["method"], fields["path"], fields["query"], fields["timestamp"], fields["nonce"],
        fields["key_id"], fields["content_sha256"],
    )
    assert built == fields["expected"].replace("\\n", "\n").encode("ascii")


# ── Valid authentication ─────────────────────────────────────────────────────

async def test_valid_signed_request_is_authenticated(client, device):
    assert _passed_auth(await post_scan(client, device, FRAME))


async def test_successful_auth_records_last_seen(client, db_session, device):
    from app.models.device import DeviceCredential, DockDevice

    assert _passed_auth(await post_scan(client, device, FRAME))
    db_session.expire_all()
    assert (await db_session.get(DockDevice, device.device_id)).last_seen_at is not None
    assert (await db_session.get(DeviceCredential, device.credential_id)).last_used_at is not None


# ── Rejections ───────────────────────────────────────────────────────────────

async def test_unsigned_request_rejected(client, device):
    resp = await client.post(
        scan_path(device.dock_id), headers={"Content-Type": "image/jpeg"}, content=FRAME
    )
    _auth_error(resp)


@pytest.mark.parametrize(
    "header,value",
    [
        ("X-Velo-Key-Id", "ABC"),
        ("X-Velo-Key-Id", "G" * 64),
        ("X-Velo-Timestamp", "-5"),
        ("X-Velo-Timestamp", "12.5"),
        ("X-Velo-Nonce", "short"),
        ("X-Velo-Nonce", "Z" * 32),
        ("X-Velo-Content-SHA256", "0" * 63),
        ("X-Velo-Signature", "!!!not-base64!!!"),
        ("X-Velo-Signature", "QUJD"),  # valid base64, too short for DER
    ],
)
async def test_malformed_headers_rejected(client, device, header, value):
    _auth_error(await post_scan(client, device, FRAME, extra_headers={header: value}))


async def test_signature_from_another_key_rejected(client, device):
    """Claims the registered key id but signs with a different key."""
    impostor = new_key()
    path = scan_path(device.dock_id)
    headers = sign_request(impostor, "POST", path, FRAME, key_id=device.key_id)
    resp = await client.post(path, headers={"Content-Type": "image/jpeg", **headers}, content=FRAME)
    _auth_error(resp)


async def test_signature_bound_to_path(client, device):
    """A signature for one path is not valid for another (same device, same dock)."""
    path = scan_path(device.dock_id)
    headers = device.sign("POST", path + "/", FRAME)
    resp = await client.post(path, headers={"Content-Type": "image/jpeg", **headers}, content=FRAME)
    _auth_error(resp)


async def test_signature_bound_to_method(client, device):
    path = scan_path(device.dock_id)
    headers = device.sign("PUT", path, FRAME)
    resp = await client.post(path, headers={"Content-Type": "image/jpeg", **headers}, content=FRAME)
    _auth_error(resp)


async def test_signature_bound_to_query(client, device):
    path = scan_path(device.dock_id)
    headers = device.sign("POST", path, FRAME)
    resp = await client.post(
        path + "?dock=other", headers={"Content-Type": "image/jpeg", **headers}, content=FRAME
    )
    _auth_error(resp)


async def test_body_swapped_after_signing_rejected(client, device, debug_scan_dir):
    """Signed digest is of FRAME; a different valid JPEG is sent."""
    other = frame_without_qr(seed=8)
    path = scan_path(device.dock_id)
    headers = device.sign("POST", path, FRAME)
    resp = await client.post(path, headers={"Content-Type": "image/jpeg", **headers}, content=other)
    _auth_error(resp)
    assert not debug_scan_dir.exists() or not any(debug_scan_dir.iterdir())


async def test_digest_header_altered_rejected(client, device):
    """Body and X-Velo-Content-SHA256 both changed: the signature no longer covers them."""
    import hashlib

    other = frame_without_qr(seed=9)
    path = scan_path(device.dock_id)
    headers = device.sign("POST", path, FRAME)
    headers["X-Velo-Content-SHA256"] = hashlib.sha256(other).hexdigest()
    resp = await client.post(path, headers={"Content-Type": "image/jpeg", **headers}, content=other)
    _auth_error(resp)


@pytest.mark.parametrize("offset", [-1, +1])
async def test_timestamp_outside_window_rejected(client, device, offset):
    skew = settings.DEVICE_AUTH_MAX_SKEW_SECONDS
    ts = int(time.time()) + offset * (skew + 5)
    _auth_error(
        await post_scan(client, device, FRAME, timestamp=ts), code="DEVICE_AUTH_TIMESTAMP_INVALID"
    )


async def test_timestamp_inside_window_accepted(client, device):
    ts = int(time.time()) - settings.DEVICE_AUTH_MAX_SKEW_SECONDS + 10
    assert _passed_auth(await post_scan(client, device, FRAME, timestamp=ts))


async def test_replayed_request_rejected(client, device):
    path = scan_path(device.dock_id)
    headers = {"Content-Type": "image/jpeg", **device.sign("POST", path, FRAME)}
    assert _passed_auth(await client.post(path, headers=headers, content=FRAME))
    _auth_error(await client.post(path, headers=headers, content=FRAME), code="DEVICE_AUTH_REPLAY")


async def test_nonce_is_per_key_and_expires_after_window(client, db_session, device, redis_mock):
    nonce = "ab" * 16
    assert _passed_auth(await post_scan(client, device, FRAME, nonce=nonce))
    key = f"velo:device_nonce:{device.key_id}:{nonce}"
    ttl = await redis_mock.ttl(key)
    # Remembered for longer than any timestamp that could still be accepted.
    assert ttl > 2 * settings.DEVICE_AUTH_MAX_SKEW_SECONDS
    other = await create_device(db_session, await create_dock(db_session))
    assert _passed_auth(await post_scan(client, other, FRAME, nonce=nonce))


async def test_unknown_device_rejected(client, device):
    stranger = new_key()
    path = scan_path(device.dock_id)
    headers = sign_request(stranger, "POST", path, FRAME)
    resp = await client.post(path, headers={"Content-Type": "image/jpeg", **headers}, content=FRAME)
    _auth_error(resp)


async def test_revoked_credential_rejected_with_generic_error(client, db_session):
    dev = await create_device(db_session, await create_dock(db_session), credential_status="REVOKED")
    _auth_error(await post_scan(client, dev, FRAME))


async def test_revoked_device_rejected_with_generic_error(client, db_session):
    dev = await create_device(db_session, await create_dock(db_session), status="REVOKED")
    _auth_error(await post_scan(client, dev, FRAME))


async def test_expired_credential_rejected(client, db_session):
    past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
    dev = await create_device(db_session, await create_dock(db_session), expires_at=past)
    _auth_error(await post_scan(client, dev, FRAME))


@pytest.mark.parametrize("status", ["PENDING", "INACTIVE"])
async def test_inactive_or_pending_device_refused(client, db_session, status):
    dev = await create_device(db_session, await create_dock(db_session), status=status)
    _auth_error(await post_scan(client, dev, FRAME), code="DEVICE_INACTIVE", status=403)


async def test_nonce_store_down_fails_closed(client, device, redis_mock, monkeypatch):
    async def broken(*args, **kwargs):
        raise RedisError("down")

    monkeypatch.setattr(redis_mock, "set", broken)
    _auth_error(
        await post_scan(client, device, FRAME), code="DEVICE_AUTH_UNAVAILABLE", status=503
    )


async def test_confirm_route_requires_device_auth(client, device):
    resp = await client.post(
        "/api/v1/rides/confirm", json={"ride_token": "x", "dock_id": str(device.dock_id)}
    )
    _auth_error(resp)
    signed = await post_confirm(client, device, {"ride_token": "x", "dock_id": str(device.dock_id)})
    assert signed.json()["error"]["code"] == "RIDE_TOKEN_INVALID"  # authenticated, token checked


# ── HTTPS (staging/production) ───────────────────────────────────────────────

async def test_plain_http_refused_when_https_required(client, device, monkeypatch):
    monkeypatch.setattr(device_auth, "_https_required", lambda: True)
    _auth_error(await post_scan(client, device, FRAME), code="DEVICE_HTTPS_REQUIRED", status=403)


async def test_https_accepted_when_required(client, device, monkeypatch):
    monkeypatch.setattr(device_auth, "_https_required", lambda: True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as https:
        assert _passed_auth(await post_scan(https, device, FRAME))


def test_https_required_exactly_in_strict_environments(monkeypatch):
    for env, strict in (("development", False), ("test", False), ("staging", True), ("production", True)):
        monkeypatch.setattr(settings, "ENVIRONMENT", env)
        assert device_auth._https_required() is strict


# ── Nothing sensitive leaks ──────────────────────────────────────────────────

async def test_rejections_leak_no_signature_or_nonce(client, device, caplog, db_session):
    nonce = "cd" * 16
    path = scan_path(device.dock_id)
    headers = device.sign("POST", path, FRAME, nonce=nonce, timestamp=int(time.time()) - 10_000)
    with caplog.at_level("DEBUG"):
        resp = await client.post(path, headers={"Content-Type": "image/jpeg", **headers}, content=FRAME)
    assert resp.status_code == 401
    for secretish in (headers["X-Velo-Signature"], nonce):
        assert secretish not in resp.text
        assert secretish not in caplog.text
    # Unauthenticated requests never write to the database.
    assert (await db_session.execute(select(AuditLog))).scalars().all() == []
