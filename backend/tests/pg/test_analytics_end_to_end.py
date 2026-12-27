"""A ride made by the real ride service (hardware path) reaches the metrics."""
from datetime import timedelta
from decimal import Decimal

from app.analytics import service
from app.audit.repository import AuditLogRepository
from app.config import settings
from app.dock.repository import DockRepository, VehicleRepository
from app.dock.schemas import VehicleCreate
from app.dock.service import DockService
from app.pricing.repository import DockPairFareRepository
from app.ride.repository import RideRepository
from app.ride.service import RideService
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService
from tests.funding import fund_real
from tests.pg.analytics_world import PilotWorld
from tests.pg.pg_support import requires_pg

pytestmark = requires_pg


async def test_enrolled_hardware_ride_is_counted(pg_factory, monkeypatch):
    monkeypatch.setattr(settings, "HARDWARE_ENABLED", True)  # test environment only
    today = service.ist_today()
    w = await PilotWorld(pg_factory).setup(start_date=today, signup_open_date=today - timedelta(days=1))
    user = await w.user()
    async with pg_factory() as s:
        rider = await service.enroll(s, user, "BMSCE", "DOCK_OBSERVED", None)
        rider.verification = "VERIFIED"
        dock_service = DockService(DockRepository(s), VehicleRepository(s))
        slot = await DockRepository(s).find_free_slot(w.a)
        if slot is None:  # docks built by the test world have no slot rows
            from app.models import DockSlot
            for dock in (w.a, w.b):
                s.add_all([DockSlot(dock_id=dock, slot_number=n) for n in (1, 2)])
            await s.flush()
            slot = await DockRepository(s).find_free_slot(w.a)
        await dock_service.add_vehicle(VehicleCreate(qr_code="qr-e2e", battery_level=90, slot_id=slot.id))
        await DockPairFareRepository(s).create(w.a, w.b, Decimal("10.00"), "INR", True)
        await fund_real(s, user, 500)  # test helper: the product cannot do this yet
        await s.commit()

    async with pg_factory() as s:
        rides = RideService(
            RideRepository(s), DockRepository(s), VehicleRepository(s),
            WalletService(WalletRepository(s), AuditLogRepository(s)), AuditLogRepository(s),
        )
        token = await rides.request_ride_token(user, w.a)
        await s.commit()
        assert token.unlock_mode == "HARDWARE"
        await rides.confirm_ride(token.ride_token, w.a)
        await rides.end_ride(user, token.ride_id, w.b)

    rows = await w.query("SELECT ride_id FROM analytics_eligible_rides(:p)")
    assert [r["ride_id"] for r in rows] == [token.ride_id]
    total = (await w.query("SELECT * FROM v_analytics_referral WHERE pilot_id = :p AND week_no IS NULL"))[0]
    assert total["organic_peer_pct"] == Decimal("100.00")
