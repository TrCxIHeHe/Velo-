"""S-H07/S-H08/S-H09 on real PostgreSQL: row locks, CAS and rollback."""
import asyncio
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from app.audit.repository import AuditLogRepository
from app.config import settings
from app.core.exceptions import (
    AppException,
    RideAlreadyActiveError,
    VehicleUnavailableError,
)
from app.dock.repository import DockRepository, VehicleRepository
from app.dock.schemas import DockCreate, VehicleCreate
from app.dock.service import DockService
from app.models import DockSlot, Ride, Vehicle, Wallet, WalletTransaction
from app.pricing.repository import DockPairFareRepository
from app.ride.repository import RideRepository
from app.ride.service import RideService
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService
from tests.funding import fund_real, fund_simulated
from tests.pg.pg_support import requires_pg

pytestmark = requires_pg


@pytest.fixture(autouse=True)
def simulator(monkeypatch):
    monkeypatch.setattr(settings, "DOCK_SIMULATOR_ENABLED", True)


def _rides(s) -> RideService:
    return RideService(
        RideRepository(s), DockRepository(s), VehicleRepository(s),
        WalletService(WalletRepository(s), AuditLogRepository(s)), AuditLogRepository(s),
    )


async def _run(factory, fn):
    async with factory() as s:
        try:
            result = await fn(s)
            await s.commit()
            return result
        except AppException as exc:
            await s.rollback()
            return exc


async def _dock(factory, name, *, slots=2, vehicles=0, demo=True):
    async with factory() as s:
        svc = DockService(DockRepository(s), VehicleRepository(s))
        dock = await svc.create_dock(
            DockCreate(name=name, location_lat=1, location_lng=1, total_slots=slots, is_demo=demo))
        for _ in range(vehicles):
            slot = await DockRepository(s).find_free_slot(dock.id)
            await svc.add_vehicle(VehicleCreate(
                qr_code=f"qr-{uuid.uuid4()}", battery_level=100, slot_id=slot.id, is_demo=demo))
        await s.commit()
        return dock.id


async def _fare(factory, a, b, amount="20.00"):
    async with factory() as s:
        await DockPairFareRepository(s).create(a, b, Decimal(amount), "INR", True)
        await s.commit()


async def _fund(factory, user_id, rupees, real=False):
    async with factory() as s:
        await (fund_real if real else fund_simulated)(s, user_id, rupees)
        await s.commit()


async def _scalar(factory, query):
    async with factory() as s:
        return (await s.execute(query)).scalar_one()


async def _active_simulated_ride(factory, pg_user, *, fare="20.00", balance=100, dest_slots=2):
    user = await pg_user()
    a = await _dock(factory, "A", vehicles=1)
    b = await _dock(factory, "B", slots=dest_slots)
    await _fare(factory, a, b, fare)
    await _fund(factory, user.id, balance)
    token = await _run(factory, lambda s: _rides(s).request_ride_token(user.id, a))
    ride = await _run(factory, lambda s: _rides(s).simulate_unlock(user.id, token.ride_id))
    assert ride.status == "ACTIVE"
    return user, a, b, ride


async def test_open_ride_partial_index_exists(pg_factory):
    indexdef = await _scalar(pg_factory, text(
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_rides_one_open_per_user'"))
    assert "UNIQUE" in indexdef and "PENDING" in indexdef and "ACTIVE" in indexdef


async def test_parallel_token_requests_create_one_open_ride(pg_factory, pg_user):
    user = await pg_user()
    a = await _dock(pg_factory, "A", vehicles=2)
    await _fund(pg_factory, user.id, 100)
    results = await asyncio.gather(*[
        _run(pg_factory, lambda s: _rides(s).request_ride_token(user.id, a)) for _ in range(5)
    ])
    assert await _scalar(pg_factory, select(func.count()).select_from(Ride).where(
        Ride.user_id == user.id, Ride.status.in_(["PENDING", "ACTIVE"]))) == 1
    failures = [r for r in results if isinstance(r, Exception)]
    assert all(isinstance(r, RideAlreadyActiveError) for r in failures)


async def test_parallel_simulate_unlock_on_single_vehicle_dock(pg_factory, pg_user):
    a = await _dock(pg_factory, "A", vehicles=1)
    users = [await pg_user(), await pg_user()]
    tokens = []
    for u in users:
        await _fund(pg_factory, u.id, 100)
        tokens.append(await _run(pg_factory, lambda s, u=u: _rides(s).request_ride_token(u.id, a)))
    results = await asyncio.gather(*[
        _run(pg_factory, lambda s, u=u, t=t: _rides(s).simulate_unlock(u.id, t.ride_id))
        for u, t in zip(users, tokens)
    ])
    active = [r for r in results if not isinstance(r, Exception)]
    assert len(active) == 1 and active[0].activation_source == "SIMULATED"
    assert sum(isinstance(r, VehicleUnavailableError) for r in results) == 1
    statuses = sorted(await _scalar(pg_factory, select(func.array_agg(Ride.status))))
    assert statuses == ["ACTIVE", "CANCELLED"]
    vehicle = await _scalar(pg_factory, select(Vehicle))
    assert vehicle.status == "IN_RIDE" and vehicle.slot_id is None


async def test_concurrent_hardware_confirms_of_one_token(pg_factory, pg_user, hardware_enabled):
    user = await pg_user()
    a = await _dock(pg_factory, "Real", vehicles=1, demo=False)
    await _fund(pg_factory, user.id, 100, real=True)
    token = await _run(pg_factory, lambda s: _rides(s).request_ride_token(user.id, a))
    assert token.unlock_mode == "HARDWARE"
    # No Redis at all: the database CAS alone guarantees one activation.
    results = await asyncio.gather(*[
        _run(pg_factory, lambda s: _rides(s).confirm_ride(token.ride_token, a)) for _ in range(4)
    ])
    assert sum(1 for r in results if not isinstance(r, Exception)) == 1
    assert await _scalar(pg_factory, select(func.count()).select_from(Ride).where(Ride.status == "ACTIVE")) == 1


async def test_concurrent_end_completes_and_debits_once(pg_factory, pg_user):
    user, _a, b, ride = await _active_simulated_ride(pg_factory, pg_user)
    results = await asyncio.gather(*[
        _run(pg_factory, lambda s: _rides(s).end_ride(user.id, ride.id, b)) for _ in range(3)
    ])
    assert all(not isinstance(r, Exception) for r in results)  # replays are idempotent
    assert await _scalar(pg_factory, select(func.count()).select_from(WalletTransaction).where(
        WalletTransaction.source == "RIDE_FARE")) == 1
    wallet = await _scalar(pg_factory, select(Wallet).where(Wallet.user_id == user.id))
    assert wallet.simulated_balance_paise == 8000


async def _unchanged(factory, user, ride_id, b, balance_paise):
    ride = await _scalar(factory, select(Ride).where(Ride.id == ride_id))
    assert ride.status == "ACTIVE" and ride.end_dock_id is None and ride.fare_paise is None
    vehicle = await _scalar(factory, select(Vehicle).where(Vehicle.id == ride.vehicle_id))
    assert vehicle.status == "IN_RIDE" and vehicle.slot_id is None
    occupied = await _scalar(factory, select(func.count()).select_from(DockSlot).where(
        DockSlot.dock_id == b, DockSlot.is_occupied.is_(True)))
    assert occupied == 0
    wallet = await _scalar(factory, select(Wallet).where(Wallet.user_id == user.id))
    assert wallet.simulated_balance_paise == balance_paise
    assert await _scalar(factory, select(func.count()).select_from(WalletTransaction).where(
        WalletTransaction.source == "RIDE_FARE")) == 0


async def test_insufficient_funds_changes_nothing(pg_factory, pg_user):
    user, _a, b, ride = await _active_simulated_ride(pg_factory, pg_user, fare="150.00", balance=100)
    result = await _run(pg_factory, lambda s: _rides(s).end_ride(user.id, ride.id, b))
    assert type(result).__name__ == "InsufficientBalanceError"
    await _unchanged(pg_factory, user, ride.id, b, 10000)


async def test_full_dock_changes_nothing(pg_factory, pg_user):
    user, _a, b, ride = await _active_simulated_ride(pg_factory, pg_user, dest_slots=1)
    async with pg_factory() as s:  # another vehicle occupies the only slot
        slot = (await s.execute(select(DockSlot).where(DockSlot.dock_id == b))).scalar_one()
        s.add(Vehicle(qr_code=f"qr-{uuid.uuid4()}", battery_level=100, slot_id=slot.id, is_demo=True))
        await s.commit()
    result = await _run(pg_factory, lambda s: _rides(s).end_ride(user.id, ride.id, b))
    assert type(result).__name__ == "DockFullError"
    ride_row = await _scalar(pg_factory, select(Ride).where(Ride.id == ride.id))
    assert ride_row.status == "ACTIVE"


async def test_injected_failure_after_writes_rolls_everything_back(pg_factory, pg_user):
    user, _a, b, ride = await _active_simulated_ride(pg_factory, pg_user)

    async def failing_end(s):
        svc = _rides(s)

        async def boom(*args, **kwargs):
            raise RuntimeError("injected failure after the ride/slot/vehicle writes")

        svc.audit_repo.log = boom  # runs after every write in _complete_active_ride
        return await svc.end_ride(user.id, ride.id, b)

    with pytest.raises(RuntimeError):
        await _run(pg_factory, failing_end)
    await _unchanged(pg_factory, user, ride.id, b, 10000)
