"""Test helpers: registered dock devices with real ECDSA P-256 keys.

Each test device generates its own key pair in memory; the database receives
only the public key, exactly as in production provisioning.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from cryptography.hazmat.primitives.asymmetric import ec

from app.devices.keys import canonical_pem, key_id_for
from app.devices.signing import sign_request
from app.models.device import DeviceCredential, DockDevice
from app.models.dock import Dock


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def public_pem(key: ec.EllipticCurvePrivateKey) -> str:
    return canonical_pem(key.public_key())


@dataclass
class TestDevice:
    __test__ = False  # not a pytest class

    device_id: uuid.UUID
    dock_id: uuid.UUID
    credential_id: uuid.UUID
    key: ec.EllipticCurvePrivateKey

    @property
    def key_id(self) -> str:
        return key_id_for(self.key.public_key())

    def sign(self, method: str, path: str, body: bytes, **overrides) -> dict[str, str]:
        return sign_request(self.key, method, path, body, **overrides)


async def create_dock(session, *, is_demo: bool = False, name: str = "Device Dock") -> uuid.UUID:
    dock = Dock(
        id=uuid.uuid4(), name=name, location_lat=12.9, location_lng=77.6, total_slots=2,
        is_active=True, is_demo=is_demo,
    )
    session.add(dock)
    await session.commit()
    return dock.id


async def create_device(
    session,
    dock_id: uuid.UUID,
    *,
    status: str = "ACTIVE",
    key: ec.EllipticCurvePrivateKey | None = None,
    credential_status: str = "ACTIVE",
    expires_at: datetime | None = None,
) -> TestDevice:
    key = key or new_key()
    device = DockDevice(
        id=uuid.uuid4(), dock_id=dock_id, name=f"test-device-{uuid.uuid4().hex[:6]}",
        status=status, activated_at=_now() if status == "ACTIVE" else None,
        revoked_at=_now() if status == "REVOKED" else None,
    )
    session.add(device)
    await session.flush()
    credential = DeviceCredential(
        id=uuid.uuid4(), device_id=device.id, key_id=key_id_for(key.public_key()),
        public_key_pem=canonical_pem(key.public_key()), algorithm="ECDSA_P256_SHA256",
        status=credential_status, expires_at=expires_at,
        revoked_at=_now() if credential_status == "REVOKED" else None,
    )
    session.add(credential)
    await session.commit()
    return TestDevice(device.id, dock_id, credential.id, key)


def scan_path(dock_id: uuid.UUID) -> str:
    return f"/api/v1/docks/{dock_id}/scan"


async def post_scan(
    client,
    device: TestDevice,
    jpeg: bytes,
    *,
    dock_id: uuid.UUID | None = None,
    content_type: str = "image/jpeg",
    signer: TestDevice | None = None,
    extra_headers: dict | None = None,
    **sign_overrides,
):
    path = scan_path(dock_id or device.dock_id)
    headers = {"Content-Type": content_type}
    headers.update((signer or device).sign("POST", path, jpeg, **sign_overrides))
    headers.update(extra_headers or {})
    return await client.post(path, headers=headers, content=jpeg)


async def post_confirm(client, device: TestDevice, payload: dict, **sign_overrides):
    path = "/api/v1/rides/confirm"
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json", **device.sign("POST", path, body, **sign_overrides)}
    return await client.post(path, headers=headers, content=body)


async def hardware_ride(db_session, redis_mock):
    """A non-demo dock with one vehicle, a funded user and a PENDING HARDWARE
    ride. Returns (dock_id, user_id, ride_token, ride_id)."""
    from app.audit.repository import AuditLogRepository
    from app.dock.repository import DockRepository, VehicleRepository
    from app.dock.schemas import DockCreate, VehicleCreate
    from app.dock.service import DockService
    from app.models.user import User
    from app.ride.repository import RideRepository
    from app.ride.service import RideService
    from app.wallet.repository import WalletRepository
    from app.wallet.service import WalletService
    from tests.funding import fund_real

    dock_repo = DockRepository(db_session)
    dock_svc = DockService(dock_repo, VehicleRepository(db_session))
    dock = await dock_svc.create_dock(
        DockCreate(name="HW Dock", location_lat=1.0, location_lng=1.0, total_slots=2)
    )
    slot = await dock_repo.find_free_slot(dock.id)
    await dock_svc.add_vehicle(
        VehicleCreate(qr_code=f"qr-{uuid.uuid4()}", battery_level=100, slot_id=slot.id)
    )
    user_id = uuid.uuid4()
    db_session.add(User(id=user_id, firebase_uid=f"uid-{user_id}", phone_number="+910000067890"))
    await db_session.flush()
    await fund_real(db_session, user_id, 500.0)
    svc = RideService(
        RideRepository(db_session), dock_repo, VehicleRepository(db_session),
        WalletService(WalletRepository(db_session), AuditLogRepository(db_session)),
        AuditLogRepository(db_session), redis_client=redis_mock,
    )
    token = await svc.request_ride_token(user_id, dock.id)
    await db_session.commit()
    return dock.id, user_id, token.ride_token, token.ride_id


async def raw_asgi_post(
    path: str,
    headers: dict[str, str],
    chunks: list[bytes],
    *,
    content_length: int | None | str = "auto",
    scheme: str = "http",
):
    """Drive the ASGI app directly (dependency overrides from the `client`
    fixture still apply). Returns (status, json_body, response_headers,
    receive_calls) so tests can prove the body was never read."""
    import json as _json

    from app.main import app

    state = {"calls": 0}
    queue = list(chunks) or [b""]

    async def receive():
        state["calls"] += 1
        if queue:
            chunk = queue.pop(0)
            return {"type": "http.request", "body": chunk, "more_body": bool(queue)}
        return {"type": "http.disconnect"}

    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    raw_headers = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    if content_length == "auto":
        raw_headers.append((b"content-length", str(sum(len(c) for c in chunks)).encode()))
    elif content_length is not None:
        raw_headers.append((b"content-length", str(content_length).encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": scheme, "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "headers": raw_headers, "client": ("127.0.0.1", 1234),
        "server": ("test", 443 if scheme == "https" else 80),
    }
    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    response_headers = {k.decode().lower(): v.decode() for k, v in start.get("headers", [])}
    return start["status"], _json.loads(payload), response_headers, state["calls"]
