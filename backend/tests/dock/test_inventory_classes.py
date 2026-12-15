"""S-H11: canonical slots, demo/real inventory classes, reclassification."""
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import InventoryClassMismatchError, SlotOccupiedError
from app.dock.repository import DockRepository, VehicleRepository
from app.models import DockSlot, Vehicle

DOCKS = "/api/v1/docks"


async def _dock(client, admin_headers, *, demo: bool, slots: int = 2) -> dict:
    r = await client.post(DOCKS, headers=admin_headers, json={
        "name": f"D-{uuid.uuid4().hex[:6]}", "location_lat": 1, "location_lng": 1,
        "total_slots": slots, "is_demo": demo})
    assert r.status_code == 201, r.text
    return (await client.get(f"{DOCKS}/{r.json()['data']['id']}")).json()["data"]


async def _add_vehicle(client, admin_headers, slot_id, *, demo: bool):
    return await client.post(f"{DOCKS}/vehicles", headers=admin_headers, json={
        "qr_code": f"qr-{uuid.uuid4()}", "slot_id": slot_id, "is_demo": demo})


async def _mirror_matches_canonical(db_session) -> bool:
    slots = (await db_session.execute(select(DockSlot))).scalars().all()
    held = {v.slot_id for v in (await db_session.execute(select(Vehicle))).scalars() if v.slot_id}
    return all(s.is_occupied == (s.id in held) for s in slots)


@pytest.mark.parametrize("dock_demo, vehicle_demo", [(True, False), (False, True)])
async def test_mixed_class_placement_rejected(client, admin_headers, dock_demo, vehicle_demo):
    dock = await _dock(client, admin_headers, demo=dock_demo)
    r = await _add_vehicle(client, admin_headers, dock["slots"][0]["id"], demo=vehicle_demo)
    assert r.status_code == 409 and r.json()["error"]["code"] == "INVENTORY_CLASS_MISMATCH"


async def test_matching_class_placement_and_public_fields(client, admin_headers, db_session):
    dock = await _dock(client, admin_headers, demo=True)
    r = await _add_vehicle(client, admin_headers, dock["slots"][0]["id"], demo=True)
    assert r.status_code == 201 and r.json()["data"]["is_demo"] is True
    detail = (await client.get(f"{DOCKS}/{dock['id']}")).json()["data"]
    assert detail["is_demo"] is True and detail["available_slots"] == 1
    assert await _mirror_matches_canonical(db_session)


async def test_occupied_slot_rejected(client, admin_headers):
    dock = await _dock(client, admin_headers, demo=False)
    slot = dock["slots"][0]["id"]
    assert (await _add_vehicle(client, admin_headers, slot, demo=False)).status_code == 201
    r = await _add_vehicle(client, admin_headers, slot, demo=False)
    assert r.status_code == 400 and r.json()["error"]["code"] == "DOCK_SLOT_OCCUPIED"


async def test_placement_uses_canonical_relation_and_corrects_a_stale_mirror(db_session):
    repo = DockRepository(db_session)
    dock = await repo.create("D", 1, 1, 2, is_demo=False)
    slot = (await db_session.execute(select(DockSlot).where(DockSlot.dock_id == dock.id))).scalars().first()
    slot.is_occupied = True  # stale mirror: nobody actually holds the slot
    vehicle = await VehicleRepository(db_session).create("qr-x", "SCOOTER", 100)
    await repo.place_vehicle(vehicle.id, slot.id)
    await db_session.refresh(slot)
    assert slot.is_occupied is True and vehicle.slot_id == slot.id

    other = await VehicleRepository(db_session).create("qr-y", "SCOOTER", 100)
    slot.is_occupied = False  # stale the other way: mirror says free, canonical says taken
    with pytest.raises(SlotOccupiedError):
        await repo.place_vehicle(other.id, slot.id)


async def test_moving_a_vehicle_keeps_its_class(db_session):
    repo = DockRepository(db_session)
    demo_a = await repo.create("A", 1, 1, 1, is_demo=True)
    real_b = await repo.create("B", 1, 1, 1, is_demo=False)
    slot_a = (await db_session.execute(select(DockSlot).where(DockSlot.dock_id == demo_a.id))).scalar_one()
    slot_b = (await db_session.execute(select(DockSlot).where(DockSlot.dock_id == real_b.id))).scalar_one()
    vehicle = await VehicleRepository(db_session).create("qr-m", "SCOOTER", 100, is_demo=True)
    await repo.place_vehicle(vehicle.id, slot_a.id)
    await repo.remove_vehicle(vehicle.id)
    with pytest.raises(InventoryClassMismatchError):
        await repo.place_vehicle(vehicle.id, slot_b.id)
    assert vehicle.is_demo is True


async def test_raw_slot_writes_are_refused(db_session):
    vehicle = await VehicleRepository(db_session).create("qr-z", "SCOOTER", 100)
    with pytest.raises(ValueError):
        await VehicleRepository(db_session).update_vehicle(vehicle.id, slot_id=uuid.uuid4())


async def test_duplicate_slot_number_rejected_by_database(db_session):
    dock = await DockRepository(db_session).create("D", 1, 1, 1)
    db_session.add(DockSlot(dock_id=dock.id, slot_number=1))
    with pytest.raises(IntegrityError, match="UNIQUE"):
        await db_session.flush()


# ── reclassification ─────────────────────────────────────────────────────────
async def test_dock_reclassification_requires_an_empty_dock(client, admin_headers):
    dock = await _dock(client, admin_headers, demo=False)
    await _add_vehicle(client, admin_headers, dock["slots"][0]["id"], demo=False)
    r = await client.patch(f"{DOCKS}/{dock['id']}", headers=admin_headers, json={"is_demo": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "DOCK_RECLASSIFY_CONFLICT"

    empty = await _dock(client, admin_headers, demo=False)
    r = await client.patch(f"{DOCKS}/{empty['id']}", headers=admin_headers, json={"is_demo": True})
    assert r.status_code == 200 and r.json()["data"]["is_demo"] is True


async def test_dock_reclassification_blocked_by_open_ride(client, world, admin_headers):
    a = await world.dock("A", vehicles=1)
    b = await world.dock("B")
    await world.fare(a, b, "20.00")
    await world.fund(100)
    r = await client.post("/api/v1/rides/token", headers=world.headers,
                          json={"dock_id": str(a), "destination_dock_id": str(b)})
    assert r.status_code == 201
    # b holds nothing but is the open ride's planned destination.
    r = await client.patch(f"{DOCKS}/{b}", headers=admin_headers, json={"is_demo": False})
    assert r.status_code == 409 and r.json()["error"]["code"] == "DOCK_RECLASSIFY_CONFLICT"


async def test_vehicle_reclassification_rules(client, admin_headers):
    dock = await _dock(client, admin_headers, demo=False)
    vid = (await _add_vehicle(client, admin_headers, dock["slots"][0]["id"], demo=False)).json()["data"]["id"]
    r = await client.patch(f"{DOCKS}/vehicles/{vid}", headers=admin_headers, json={"is_demo": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "VEHICLE_RECLASSIFY_CONFLICT"
    loose = (await _add_vehicle(client, admin_headers, None, demo=False)).json()["data"]["id"]
    r = await client.patch(f"{DOCKS}/vehicles/{loose}", headers=admin_headers, json={"is_demo": True})
    assert r.status_code == 200 and r.json()["data"]["is_demo"] is True


async def test_vehicle_status_is_validated(client, admin_headers):
    vid = (await _add_vehicle(client, admin_headers, None, demo=False)).json()["data"]["id"]
    r = await client.patch(f"{DOCKS}/vehicles/{vid}", headers=admin_headers, json={"status": "STOLEN"})
    assert r.status_code == 422
    r = await client.patch(f"{DOCKS}/vehicles/{uuid.uuid4()}", headers=admin_headers, json={"status": "AVAILABLE"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "VEHICLE_NOT_FOUND"


async def test_mirror_stays_consistent_through_a_ride(client, world, db_session):
    a = await world.dock("A", vehicles=1)
    b = await world.dock("B")
    await world.fare(a, b, "20.00")
    await world.fund(100)
    ride = await world.start_ride(a)
    assert await _mirror_matches_canonical(db_session)
    await world.fund_real(0.01)  # irrelevant to a simulated ride
    r = await client.post(f"/api/v1/rides/{ride.id}/end", headers=world.headers, json={"dock_id": str(b)})
    assert r.status_code == 200
    assert await _mirror_matches_canonical(db_session)
