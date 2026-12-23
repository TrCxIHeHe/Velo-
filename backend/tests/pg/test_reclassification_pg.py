"""S-H11 on PostgreSQL: dock reclassification races. Either the
reclassification wins (the other request then fails its class check) or it
gets 409; a mixed-class placement or ride never results."""
import asyncio
import uuid

import pytest
from sqlalchemy import select

from app.config import settings
from app.core.exceptions import (
    AppException,
    DockReclassifyConflictError,
    InventoryClassMismatchError,
    RideEndDockClassMismatchError,
)
from app.dock.repository import DockRepository, VehicleRepository
from app.dock.schemas import DockCreate, DockUpdate
from app.dock.service import DockService
from app.models import Dock, DockSlot, Ride, Vehicle
from tests.pg.pg_support import requires_pg
from tests.pg.test_rides_pg import _dock, _fare, _fund, _rides, _run

pytestmark = requires_pg

ROUNDS = 6


@pytest.fixture(autouse=True)
def simulator(monkeypatch):
    monkeypatch.setattr(settings, "DOCK_SIMULATOR_ENABLED", True)


def _docks(s) -> DockService:
    return DockService(DockRepository(s), VehicleRepository(s))


async def _reclassify(factory, dock_id, demo):
    return await _run(factory, lambda s: _docks(s).update_dock(dock_id, DockUpdate(is_demo=demo)))


async def test_reclassify_vs_placement_never_mixes(pg_factory):
    for _ in range(ROUNDS):
        async with pg_factory() as s:
            dock = await DockRepository(s).create("Empty", 1, 1, 1, is_demo=True)
            vehicle = await VehicleRepository(s).create(f"qr-{uuid.uuid4()}", "SCOOTER", 100, is_demo=True)
            slot = (await s.execute(select(DockSlot).where(DockSlot.dock_id == dock.id))).scalar_one()
            await s.commit()
            dock_id, vehicle_id, slot_id = dock.id, vehicle.id, slot.id

        place, reclass = await asyncio.gather(
            _run(pg_factory, lambda s, v=vehicle_id, sl=slot_id: DockRepository(s).place_vehicle(v, sl)),
            _reclassify(pg_factory, dock_id, False),
        )
        placed = not isinstance(place, Exception)
        reclassified = not isinstance(reclass, Exception)
        assert placed != reclassified  # exactly one wins
        if placed:
            assert isinstance(reclass, DockReclassifyConflictError)
        else:
            assert isinstance(place, InventoryClassMismatchError)
        async with pg_factory() as s:
            d = await s.get(Dock, dock_id)
            v = await s.get(Vehicle, vehicle_id)
            assert v.slot_id is None or v.is_demo == d.is_demo


async def test_reclassify_vs_token_request_never_mixes(pg_factory, pg_user):
    for _ in range(ROUNDS):
        user = await pg_user()
        a = await _dock(pg_factory, "Origin", vehicles=1, demo=True)
        b = await _dock(pg_factory, "Dest", demo=True)
        await _fare(pg_factory, a, b)
        await _fund(pg_factory, user.id, 100)

        token, reclass = await asyncio.gather(
            _run(pg_factory, lambda s, u=user.id, o=a, d=b: _rides(s).request_ride_token(u, o, d)),
            _reclassify(pg_factory, b, False),
        )
        issued = not isinstance(token, Exception)
        reclassified = not isinstance(reclass, Exception)
        assert issued != reclassified
        if issued:
            assert isinstance(reclass, DockReclassifyConflictError)
        else:
            assert isinstance(token, RideEndDockClassMismatchError)
        async with pg_factory() as s:
            open_rides = (await s.execute(select(Ride).where(
                Ride.user_id == user.id, Ride.status == "PENDING"))).scalars().all()
            dest = await s.get(Dock, b)
            for ride in open_rides:
                assert ride.planned_end_dock_id != b or dest.is_demo is True


async def test_reclassify_is_refused_while_a_ride_is_active(pg_factory, pg_user):
    user = await pg_user()
    a = await _dock(pg_factory, "A", vehicles=1, demo=True)
    b = await _dock(pg_factory, "B", demo=True)
    await _fare(pg_factory, a, b)
    await _fund(pg_factory, user.id, 100)
    token = await _run(pg_factory, lambda s: _rides(s).request_ride_token(user.id, a))
    await _run(pg_factory, lambda s: _rides(s).simulate_unlock(user.id, token.ride_id))
    # The origin is now empty (vehicle out on the ride) but the ride is open.
    result = await _reclassify(pg_factory, a, False)
    assert isinstance(result, DockReclassifyConflictError)
    assert isinstance(result, AppException)


async def test_create_dock_reports_class(pg_factory):
    async with pg_factory() as s:
        dock = await _docks(s).create_dock(
            DockCreate(name="N", location_lat=1, location_lng=1, total_slots=1, is_demo=True))
        await s.commit()
    assert dock.is_demo is True
