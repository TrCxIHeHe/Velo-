"""Capability ``dock_identity_binding`` (HW-H01/HW-H03): the dock a hardware
request acts for is resolved from the authenticated device's registry entry.
A dock id supplied by the firmware (URL or body) is never proof of identity:
it must agree with the registry or the request is refused before any work.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import AuditLog, Ride
from app.models.device import DockDevice
from tests.devices.support import (
    create_device,
    create_dock,
    hardware_ride,
    post_confirm,
    post_scan,
)
from tests.dock.qr_frames import frame_with_qr

pytestmark = pytest.mark.usefixtures("hardware_enabled")


async def _ride_status(db_session, ride_id) -> str:
    db_session.expire_all()
    return (await db_session.get(Ride, ride_id)).status


async def test_scan_activates_ride_at_the_devices_registered_dock(client, db_session, redis_mock):
    dock_id, _, token, ride_id = await hardware_ride(db_session, redis_mock)
    device = await create_device(db_session, dock_id)
    resp = await post_scan(client, device, frame_with_qr(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["start_dock_id"] == str(dock_id)
    assert await _ride_status(db_session, ride_id) == "ACTIVE"
    audit = (await db_session.execute(
        select(AuditLog).where(AuditLog.action == "DOCK_SCAN_SUCCESS")
    )).scalar_one()
    assert f"device={device.device_id}" in audit.meta


async def test_device_cannot_act_for_another_dock_via_url(
    client, db_session, redis_mock, debug_scan_dir
):
    """Device registered at dock B posts a genuine dock-A QR to dock A's URL."""
    dock_a, _, token, ride_id = await hardware_ride(db_session, redis_mock)
    device_b = await create_device(db_session, await create_dock(db_session))
    resp = await post_scan(client, device_b, frame_with_qr(token), dock_id=dock_a)
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "DEVICE_DOCK_MISMATCH"
    assert await _ride_status(db_session, ride_id) == "PENDING"
    assert not debug_scan_dir.exists() or not any(debug_scan_dir.iterdir())


async def test_url_dock_that_does_not_exist_is_refused(client, db_session):
    device = await create_device(db_session, await create_dock(db_session))
    resp = await post_scan(client, device, frame_with_qr("x"), dock_id=uuid.uuid4())
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "DEVICE_DOCK_MISMATCH"


async def test_confirm_uses_registry_dock_and_refuses_body_mismatch(client, db_session, redis_mock):
    dock_a, _, token, ride_id = await hardware_ride(db_session, redis_mock)
    device_b = await create_device(db_session, await create_dock(db_session))

    # Body claims dock A, signature is dock B's device: refused.
    resp = await post_confirm(client, device_b, {"ride_token": token, "dock_id": str(dock_a)})
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "DEVICE_DOCK_MISMATCH"
    assert await _ride_status(db_session, ride_id) == "PENDING"

    # Dock A's own device confirms.
    device_a = await create_device(db_session, dock_a)
    resp = await post_confirm(client, device_a, {"ride_token": token, "dock_id": str(dock_a)})
    assert resp.status_code == 200, resp.text
    assert await _ride_status(db_session, ride_id) == "ACTIVE"


async def test_confirm_body_is_validated_after_authentication(client, db_session):
    device = await create_device(db_session, await create_dock(db_session))
    resp = await post_confirm(client, device, {"ride_token": "x"})  # no dock_id
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_one_live_device_per_dock_enforced_by_database(db_session):
    dock_id = await create_dock(db_session)
    await create_device(db_session, dock_id)
    db_session.add(DockDevice(id=uuid.uuid4(), dock_id=dock_id, name="second", status="PENDING"))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


async def test_revoked_device_does_not_hold_the_dock(db_session):
    dock_id = await create_dock(db_session)
    await create_device(db_session, dock_id, status="REVOKED")
    await create_device(db_session, dock_id)  # no IntegrityError
