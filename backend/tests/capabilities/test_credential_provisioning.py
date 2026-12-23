"""Capability ``credential_provisioning`` (HW-H01): per-device credentials are
registered, activated, deactivated, rotated and revoked through the admin
API; the server stores public keys only and never returns key material.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from sqlalchemy import select

from app.models import AuditLog
from app.models.device import DeviceCredential, DockDevice
from tests.devices.support import (
    TestDevice,
    create_dock,
    new_key,
    post_scan,
    public_pem,
)
from tests.dock.qr_frames import frame_without_qr

pytestmark = pytest.mark.usefixtures("hardware_enabled")

BASE = "/api/v1/admin/devices"
FRAME = frame_without_qr(seed=11)


def _authenticated(resp) -> bool:
    return resp.status_code == 422 and resp.json()["error"]["code"] == "DOCK_SCAN_QR_NOT_FOUND"


@pytest_asyncio.fixture
async def dock_id(db_session):
    return await create_dock(db_session)


async def _register(client, admin_headers, dock_id, key=None, **extra):
    body = {"dock_id": str(dock_id), "name": "gate-01", **extra}
    if key is not None:
        body["public_key_pem"] = public_pem(key)
    return await client.post(BASE, json=body, headers=admin_headers)


def _as_device(data, key) -> TestDevice:
    cred = next(c for c in data["credentials"]
                if c["key_id"] == hashlib.sha256(
                    key.public_key().public_bytes(
                        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
                    )).hexdigest())
    return TestDevice(uuid.UUID(data["id"]), uuid.UUID(data["dock_id"]), uuid.UUID(cred["id"]), key)


# ── Registration ─────────────────────────────────────────────────────────────

async def test_register_stores_public_key_only_and_returns_no_key_material(
    client, admin_headers, dock_id, db_session
):
    key = new_key()
    resp = await _register(client, admin_headers, dock_id, key, hardware_serial="AA:BB:CC:01")
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    assert data["status"] == "PENDING" and data["dock_id"] == str(dock_id)
    [cred] = data["credentials"]
    spki = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    assert cred["key_id"] == hashlib.sha256(spki).hexdigest()
    assert cred["status"] == "ACTIVE" and cred["algorithm"] == "ECDSA_P256_SHA256"
    assert "BEGIN" not in resp.text and "public_key_pem" not in resp.text

    stored = (await db_session.execute(select(DeviceCredential))).scalar_one()
    assert "PRIVATE" not in stored.public_key_pem
    assert stored.public_key_pem.startswith("-----BEGIN PUBLIC KEY-----")


async def test_pending_device_cannot_authenticate_until_activated(client, admin_headers, dock_id):
    key = new_key()
    data = (await _register(client, admin_headers, dock_id, key)).json()["data"]
    device = _as_device(data, key)
    resp = await post_scan(client, device, FRAME)
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "DEVICE_INACTIVE"

    act = await client.post(f"{BASE}/{data['id']}/activate", headers=admin_headers)
    assert act.status_code == 200 and act.json()["data"]["status"] == "ACTIVE"
    assert _authenticated(await post_scan(client, device, FRAME))


async def test_activation_requires_an_active_credential(client, admin_headers, dock_id):
    data = (await _register(client, admin_headers, dock_id)).json()["data"]
    resp = await client.post(f"{BASE}/{data['id']}/activate", headers=admin_headers)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "DEVICE_INVALID_STATE"


def _rsa_pem() -> str:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()


def _p384_pem() -> str:
    return ec.generate_private_key(ec.SECP384R1()).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()


def _private_pem() -> str:
    return new_key().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


@pytest.mark.parametrize(
    "pem_factory",
    [lambda: "not a key", _rsa_pem, _p384_pem, _private_pem],
    ids=["garbage", "rsa", "p384", "private-key"],
)
async def test_invalid_public_keys_rejected_and_nothing_created(
    client, admin_headers, dock_id, db_session, pem_factory
):
    resp = await client.post(
        BASE, json={"dock_id": str(dock_id), "name": "x", "public_key_pem": pem_factory()},
        headers=admin_headers,
    )
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "DEVICE_PUBLIC_KEY_INVALID"
    db_session.expire_all()
    assert (await db_session.execute(select(DockDevice))).scalars().all() == []


async def test_unknown_dock_rejected(client, admin_headers):
    resp = await _register(client, admin_headers, uuid.uuid4(), new_key())
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "DOCK_NOT_FOUND"


async def test_admin_role_required(client, auth_headers, dock_id):
    body = {"dock_id": str(dock_id), "name": "x"}
    assert (await client.post(BASE, json=body)).status_code == 401
    resp = await client.post(BASE, json=body, headers=auth_headers)
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "AUTH_FORBIDDEN"
    assert (await client.get(BASE, headers=auth_headers)).status_code == 403


async def test_same_key_cannot_be_registered_twice(client, admin_headers, db_session):
    key = new_key()
    first = await _register(client, admin_headers, await create_dock(db_session), key)
    assert first.status_code == 201
    second = await _register(client, admin_headers, await create_dock(db_session), key)
    assert second.status_code == 409 and second.json()["error"]["code"] == "DEVICE_CREDENTIAL_EXISTS"


async def test_duplicate_hardware_serial_rejected(client, admin_headers, db_session):
    await _register(client, admin_headers, await create_dock(db_session), hardware_serial="SN-1")
    resp = await _register(client, admin_headers, await create_dock(db_session), hardware_serial="SN-1")
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "DEVICE_SERIAL_TAKEN"


# ── Rotation ─────────────────────────────────────────────────────────────────

async def test_rotation_overlap_then_old_key_revoked(client, admin_headers, dock_id):
    old_key, new_key_ = new_key(), new_key()
    data = (await _register(client, admin_headers, dock_id, old_key)).json()["data"]
    await client.post(f"{BASE}/{data['id']}/activate", headers=admin_headers)
    old = _as_device(data, old_key)

    added = await client.post(
        f"{BASE}/{data['id']}/credentials", json={"public_key_pem": public_pem(new_key_)},
        headers=admin_headers,
    )
    assert added.status_code == 201
    new = _as_device(added.json()["data"], new_key_)
    # Overlap: both keys work while the device switches over.
    assert _authenticated(await post_scan(client, old, FRAME))
    assert _authenticated(await post_scan(client, new, FRAME))

    # A third active key is refused.
    third = await client.post(
        f"{BASE}/{data['id']}/credentials", json={"public_key_pem": public_pem(new_key())},
        headers=admin_headers,
    )
    assert third.status_code == 409 and third.json()["error"]["code"] == "DEVICE_CREDENTIAL_LIMIT"

    revoked = await client.post(
        f"{BASE}/{data['id']}/credentials/{old.credential_id}/revoke", headers=admin_headers
    )
    assert revoked.status_code == 200
    statuses = {c["id"]: c["status"] for c in revoked.json()["data"]["credentials"]}
    assert statuses[str(old.credential_id)] == "REVOKED"
    assert statuses[str(new.credential_id)] == "ACTIVE"

    resp = await post_scan(client, old, FRAME)
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "DEVICE_AUTH_INVALID"
    assert _authenticated(await post_scan(client, new, FRAME))


async def test_credential_expiry(client, admin_headers, dock_id, db_session):
    key = new_key()
    data = (await _register(client, admin_headers, dock_id)).json()["data"]
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    resp = await client.post(
        f"{BASE}/{data['id']}/credentials",
        json={"public_key_pem": public_pem(key), "expires_at": past}, headers=admin_headers,
    )
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "DEVICE_INVALID_STATE"

    future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    resp = await client.post(
        f"{BASE}/{data['id']}/credentials",
        json={"public_key_pem": public_pem(key), "expires_at": future}, headers=admin_headers,
    )
    assert resp.status_code == 201
    await client.post(f"{BASE}/{data['id']}/activate", headers=admin_headers)
    device = _as_device(resp.json()["data"], key)
    assert _authenticated(await post_scan(client, device, FRAME))

    cred = await db_session.get(DeviceCredential, device.credential_id)
    cred.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    await db_session.commit()
    assert (await post_scan(client, device, FRAME)).status_code == 401


# ── Deactivation / revocation ────────────────────────────────────────────────

async def test_deactivate_and_reactivate(client, admin_headers, dock_id):
    key = new_key()
    data = (await _register(client, admin_headers, dock_id, key)).json()["data"]
    await client.post(f"{BASE}/{data['id']}/activate", headers=admin_headers)
    device = _as_device(data, key)

    off = await client.post(f"{BASE}/{data['id']}/deactivate", headers=admin_headers)
    assert off.json()["data"]["status"] == "INACTIVE"
    resp = await post_scan(client, device, FRAME)
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "DEVICE_INACTIVE"

    await client.post(f"{BASE}/{data['id']}/activate", headers=admin_headers)
    assert _authenticated(await post_scan(client, device, FRAME))


async def test_revocation_is_terminal_and_frees_the_dock(client, admin_headers, dock_id):
    key = new_key()
    data = (await _register(client, admin_headers, dock_id, key)).json()["data"]
    await client.post(f"{BASE}/{data['id']}/activate", headers=admin_headers)
    device = _as_device(data, key)

    taken = await _register(client, admin_headers, dock_id, new_key())
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "DEVICE_DOCK_TAKEN"

    rev = await client.post(f"{BASE}/{data['id']}/revoke", headers=admin_headers)
    assert rev.json()["data"]["status"] == "REVOKED"
    assert all(c["status"] == "REVOKED" for c in rev.json()["data"]["credentials"])
    resp = await post_scan(client, device, FRAME)
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "DEVICE_AUTH_INVALID"

    for action in ("activate", "deactivate"):
        r = await client.post(f"{BASE}/{data['id']}/{action}", headers=admin_headers)
        assert r.status_code == 409
    r = await client.post(
        f"{BASE}/{data['id']}/credentials", json={"public_key_pem": public_pem(new_key())},
        headers=admin_headers,
    )
    assert r.status_code == 409

    # Replacement hardware can now be registered for the same dock.
    assert (await _register(client, admin_headers, dock_id, new_key())).status_code == 201


async def test_lifecycle_is_audited(client, admin_headers, dock_id, db_session):
    key = new_key()
    data = (await _register(client, admin_headers, dock_id, key)).json()["data"]
    for action in ("activate", "deactivate", "revoke"):
        await client.post(f"{BASE}/{data['id']}/{action}", headers=admin_headers)
    actions = [
        a.action for a in (await db_session.execute(
            select(AuditLog).where(AuditLog.resource_id == data["id"]).order_by(AuditLog.created_at)
        )).scalars()
    ]
    assert actions == [
        "DEVICE_REGISTERED", "DEVICE_CREDENTIAL_ADDED", "DEVICE_ACTIVATED",
        "DEVICE_DEACTIVATED", "DEVICE_REVOKED",
    ]


async def test_list_and_get(client, admin_headers, dock_id):
    data = (await _register(client, admin_headers, dock_id, new_key())).json()["data"]
    listed = await client.get(BASE, params={"dock_id": str(dock_id)}, headers=admin_headers)
    assert [d["id"] for d in listed.json()["data"]] == [data["id"]]
    got = await client.get(f"{BASE}/{data['id']}", headers=admin_headers)
    assert got.json()["data"]["id"] == data["id"]
    missing = await client.get(f"{BASE}/{uuid.uuid4()}", headers=admin_headers)
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "DEVICE_NOT_FOUND"
