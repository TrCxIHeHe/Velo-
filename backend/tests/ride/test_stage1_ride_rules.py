"""S-H07/S-H08/S-H09 (Stage 1): unlock modes, simulate-unlock, activation
source, end-dock class rules, fund mapping, Redis policy."""
import uuid
from datetime import datetime, timezone

import pytest
from redis.exceptions import RedisError
from sqlalchemy import select

from app.config import settings
from app.core.exceptions import RideTokenReusedError, VehicleUnavailableError
from app.models import Notification, Ride, Vehicle, WalletTransaction
from app.ride import service as ride_service_module
from tests.devices.support import create_device, post_confirm

TOKEN = "/api/v1/rides/token"


async def _token(client, world, dock_id, **extra):
    return await client.post(TOKEN, headers=world.headers, json={"dock_id": str(dock_id), **extra})


async def _simulated_ride(client, world, *, fare="20.00", balance=100):
    a = await world.dock("A", vehicles=1)
    b = await world.dock("B")
    await world.fare(a, b, fare)
    await world.fund(balance)
    tok = (await _token(client, world, a)).json()["data"]
    r = await client.post(f"/api/v1/rides/{tok['ride_id']}/simulate-unlock", headers=world.headers)
    assert r.status_code == 200, r.text
    return a, b, r.json()["data"]


# ── unlock modes ─────────────────────────────────────────────────────────────
async def test_demo_dock_token_is_simulated_and_activation_is_recorded(client, world, db_session):
    _a, _b, ride = await _simulated_ride(client, world)
    assert ride["status"] == "ACTIVE" and ride["activation_source"] == "SIMULATED"
    note = (await db_session.execute(select(Notification))).scalars().all()
    assert any("simulated, no physical unlock" in n.body for n in note)


async def test_real_dock_without_hardware_gives_no_pending_ride(client, world, db_session):
    a = await world.dock("Real", vehicles=1, demo=False)
    await world.fund(100)
    r = await _token(client, world, a)
    assert r.status_code == 503 and r.json()["error"]["code"] == "RIDE_UNLOCK_UNAVAILABLE"
    assert (await db_session.execute(select(Ride))).scalars().all() == []


async def test_demo_dock_with_simulator_off(client, world, monkeypatch):
    a = await world.dock("A", vehicles=1)
    await world.fund(100)
    monkeypatch.setattr(settings, "DOCK_SIMULATOR_ENABLED", False)
    r = await _token(client, world, a)
    assert r.status_code == 503 and r.json()["error"]["code"] == "RIDE_UNLOCK_UNAVAILABLE"


async def test_production_policy_blocks_simulation(client, world, monkeypatch):
    a = await world.dock("A", vehicles=1)
    await world.fund(100)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "DEMO_USER_ALLOWLIST", "")
    r = await _token(client, world, a)
    assert r.status_code == 403 and r.json()["error"]["code"] == "RIDE_SIMULATION_FORBIDDEN"
    monkeypatch.setattr(settings, "DEMO_USER_ALLOWLIST", str(world.user_id))
    assert (await _token(client, world, a)).json()["data"]["unlock_mode"] == "SIMULATED"


async def test_token_destination_must_match_origin_class(client, world):
    a = await world.dock("A", vehicles=1)
    real = await world.dock("Real", demo=False)
    await world.fund(100)
    r = await _token(client, world, a, destination_dock_id=str(real))
    assert r.status_code == 409 and r.json()["error"]["code"] == "RIDE_END_DOCK_CLASS_MISMATCH"


async def test_simulated_token_needs_simulated_funds(client, world, db_session):
    a = await world.dock("A", vehicles=1)
    await world.fund_real(500)  # REAL money never pays for a simulated ride
    r = await _token(client, world, a)
    assert r.status_code == 400 and r.json()["error"]["code"] == "WALLET_INSUFFICIENT_BALANCE"


# ── simulate-unlock ──────────────────────────────────────────────────────────
async def test_simulate_unlock_errors(client, world, monkeypatch, other_auth_headers):
    a = await world.dock("A", vehicles=1)
    await world.fund(100)
    ride_id = (await _token(client, world, a)).json()["data"]["ride_id"]
    url = f"/api/v1/rides/{ride_id}/simulate-unlock"

    r = await client.post(url, headers=other_auth_headers)
    assert r.status_code == 403 and r.json()["error"]["code"] == "RIDE_FORBIDDEN"

    monkeypatch.setattr(settings, "DOCK_SIMULATOR_ENABLED", False)
    r = await client.post(url, headers=world.headers)
    assert r.status_code == 503 and r.json()["error"]["code"] == "RIDE_SIMULATOR_DISABLED"
    monkeypatch.setattr(settings, "DOCK_SIMULATOR_ENABLED", True)

    assert (await client.post(url, headers=world.headers)).status_code == 200
    r = await client.post(url, headers=world.headers)
    assert r.status_code == 409 and r.json()["error"]["code"] == "RIDE_INVALID_STATE"


async def test_simulate_unlock_refused_at_real_dock(client, world, hardware_enabled):
    a = await world.dock("Real", vehicles=1, demo=False)
    await world.fund_real(100)
    tok = (await _token(client, world, a)).json()["data"]
    assert tok["unlock_mode"] == "HARDWARE"
    r = await client.post(f"/api/v1/rides/{tok['ride_id']}/simulate-unlock", headers=world.headers)
    assert r.status_code == 409 and r.json()["error"]["code"] == "RIDE_DOCK_NOT_DEMO"


async def test_hardware_confirm_refused_at_demo_dock(client, world, db_session, hardware_enabled):
    a = await world.dock("A", vehicles=1)
    await world.fund(100)
    tok = (await _token(client, world, a)).json()["data"]
    device = await create_device(db_session, a)
    r = await post_confirm(client, device, {"ride_token": tok["ride_token"], "dock_id": str(a)})
    assert r.status_code == 409 and r.json()["error"]["code"] == "RIDE_DOCK_IS_DEMO"


async def test_no_vehicle_at_activation_cancels_and_persists(client, world, db_session):
    a = await world.dock("A", vehicles=1)
    await world.fund(100)
    ride_id = (await _token(client, world, a)).json()["data"]["ride_id"]
    v = (await db_session.execute(select(Vehicle))).scalar_one()
    v.status = "MAINTENANCE"
    await db_session.commit()
    r = await client.post(f"/api/v1/rides/{ride_id}/simulate-unlock", headers=world.headers)
    assert r.status_code == 409 and r.json()["error"]["code"] == "VEHICLE_UNAVAILABLE"
    db_session.expire_all()
    ride = await db_session.get(Ride, uuid.UUID(ride_id))
    assert ride.status == "CANCELLED" and ride.activation_source is None


# ── end: class rule and fund mapping ─────────────────────────────────────────
async def test_simulated_ride_cannot_end_at_real_dock(client, world):
    _a, _b, ride = await _simulated_ride(client, world)
    real = await world.dock("Real", demo=False)
    r = await client.post(f"/api/v1/rides/{ride['id']}/end", headers=world.headers, json={"dock_id": str(real)})
    assert r.status_code == 409 and r.json()["error"]["code"] == "RIDE_END_DOCK_CLASS_MISMATCH"
    q = await client.get(f"/api/v1/rides/{ride['id']}/fare-estimate?destination_dock_id={real}",
                         headers=world.headers)
    assert q.status_code == 409


async def test_simulated_ride_debits_simulated_fund_only(client, world, db_session):
    await world.fund_real(1000)
    _a, b, ride = await _simulated_ride(client, world, fare="25.50")
    q = (await client.get(f"/api/v1/rides/{ride['id']}/fare-estimate?destination_dock_id={b}",
                          headers=world.headers)).json()["data"]
    assert q["funding_fund_type"] == "SIMULATED" and q["fare_paise"] == 2550
    assert q["wallet_balance_paise"] == 10000 and q["wallet_balance"] == 1100.0
    r = await client.post(f"/api/v1/rides/{ride['id']}/end", headers=world.headers, json={"dock_id": str(b)})
    assert r.status_code == 200 and r.json()["data"]["fare_paise"] == 2550
    wallet = (await client.get("/api/v1/wallet", headers=world.headers)).json()["data"]
    assert (wallet["real_balance_paise"], wallet["simulated_balance_paise"]) == (100000, 7450)
    debit = (await db_session.execute(
        select(WalletTransaction).where(WalletTransaction.source == "RIDE_FARE"))).scalar_one()
    assert debit.fund_type == "SIMULATED"


async def test_real_money_cannot_cover_a_short_simulated_fund(client, world):
    await world.fund_real(1000)
    _a, b, ride = await _simulated_ride(client, world, fare="150.00", balance=100)
    r = await client.post(f"/api/v1/rides/{ride['id']}/end", headers=world.headers, json={"dock_id": str(b)})
    assert r.status_code == 400 and r.json()["error"]["code"] == "WALLET_INSUFFICIENT_BALANCE"
    assert (await client.get(f"/api/v1/rides/{ride['id']}", headers=world.headers)).json()["data"]["status"] == "ACTIVE"


async def _force_active(db_session, world, a, source):
    """An ACTIVE ride as left by an earlier release (LEGACY) or by bad data."""
    vehicle = (await db_session.execute(select(Vehicle))).scalars().first()
    vehicle.status, vehicle.slot_id = "IN_RIDE", None
    ride = Ride(user_id=world.user_id, start_dock_id=a, vehicle_id=vehicle.id, status="ACTIVE",
                started_at=datetime.now(timezone.utc).replace(tzinfo=None), activation_source=source)
    db_session.add(ride)
    await db_session.commit()
    return ride.id  # plain id: the shared session is rolled back by failed requests


async def test_legacy_ride_ends_at_real_dock_and_debits_simulated(client, world, db_session):
    a = await world.dock("OldA", vehicles=1, demo=False)
    b = await world.dock("OldB", demo=False)
    demo = await world.dock("Demo")
    await world.fare(a, b, "20.00")
    await world.fund(100)
    ride_id = await _force_active(db_session, world, a, "LEGACY")
    r = await client.post(f"/api/v1/rides/{ride_id}/end", headers=world.headers, json={"dock_id": str(demo)})
    assert r.status_code == 409 and r.json()["error"]["code"] == "RIDE_END_DOCK_CLASS_MISMATCH"
    r = await client.post(f"/api/v1/rides/{ride_id}/end", headers=world.headers, json={"dock_id": str(b)})
    assert r.status_code == 200
    wallet = (await client.get("/api/v1/wallet", headers=world.headers)).json()["data"]
    assert wallet["simulated_balance_paise"] == 8000 and wallet["real_balance_paise"] == 0


async def test_active_ride_without_source_is_rejected_by_the_database(world, db_session):
    """ck_rides_activation_source_state: ACTIVE/COMPLETED always carry a source."""
    from sqlalchemy.exc import IntegrityError

    a = await world.dock("A", vehicles=1, demo=False)
    with pytest.raises(IntegrityError, match="ck_rides_activation_source_state"):
        await _force_active(db_session, world, a, None)


def test_unresolvable_activation_source_never_defaults():
    from types import SimpleNamespace

    from app.core.exceptions import RideFundUnresolvedError

    for source in (None, "MANUAL"):
        ride = SimpleNamespace(id=uuid.uuid4(), activation_source=source)
        with pytest.raises(RideFundUnresolvedError):
            ride_service_module.fund_for_ride(ride)
        with pytest.raises(RideFundUnresolvedError):
            ride_service_module.end_dock_class_allowed(ride, vehicle_is_demo=False, end_dock_is_demo=False)


def test_fund_mapping_is_explicit():
    assert ride_service_module.RIDE_FUND_BY_ACTIVATION_SOURCE == {
        "SIMULATED": "SIMULATED", "HARDWARE": "REAL", "LEGACY": "SIMULATED"}


# ── Redis policy (hardware path) ─────────────────────────────────────────────
class _DownRedis:
    async def set(self, *a, **k):
        raise RedisError("down")

    async def delete(self, *a, **k):
        raise RedisError("down")


async def test_redis_down_still_activates_once(world, hardware_enabled):
    a = await world.dock("Real", vehicles=1, demo=False)
    await world.fund_real(100)
    svc = world.service()
    svc.redis = _DownRedis()
    token = await svc.request_ride_token(world.user_id, a)
    await world.db.commit()
    ride = await svc.confirm_ride(token.ride_token, a)
    assert ride.status == "ACTIVE" and ride.activation_source == "HARDWARE"
    with pytest.raises(RideTokenReusedError):  # the DB CAS is the boundary
        await svc.confirm_ride(token.ride_token, a)


async def test_failed_activation_releases_the_redis_key(world, hardware_enabled, redis_mock):
    a = await world.dock("Real", vehicles=1, demo=False)
    await world.fund_real(100)
    svc = world.service()
    token = await svc.request_ride_token(world.user_id, a)
    v = (await world.db.execute(select(Vehicle))).scalar_one()
    v.status = "MAINTENANCE"
    await world.db.commit()
    with pytest.raises(VehicleUnavailableError):
        await svc.confirm_ride(token.ride_token, a)
    assert await redis_mock.keys("ride_token_used:*") == []


def test_integrity_error_narrowing():
    class Orig:
        def __init__(self, text):
            self.text = text

        def __str__(self):
            return self.text

    from sqlalchemy.exc import IntegrityError

    assert ride_service_module._is_open_ride_conflict(
        IntegrityError("x", {}, Orig('duplicate key value violates unique constraint "uq_rides_one_open_per_user"')))
    assert ride_service_module._is_open_ride_conflict(
        IntegrityError("x", {}, Orig("UNIQUE constraint failed: rides.user_id")))
    assert not ride_service_module._is_open_ride_conflict(
        IntegrityError("x", {}, Orig("FOREIGN KEY constraint failed")))
