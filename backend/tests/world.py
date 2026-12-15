"""Shared builders for ride / pricing / recovery tests.

Setup data is COMMITTED: ``RideService.end_ride`` rolls the session back on any
failure, so only committed rows survive a failed end — exactly like production.
"""
import uuid
from decimal import Decimal

from sqlalchemy import select

from app.audit.repository import AuditLogRepository
from app.core.money import paise_to_rupees
from app.dock.repository import DockRepository, VehicleRepository
from app.dock.schemas import DockCreate, VehicleCreate
from app.dock.service import DockService
from app.models import DockSlot, Vehicle, Wallet, WalletTransaction
from app.pricing.repository import DockPairFareRepository
from app.ride.repository import RideRepository
from app.ride.service import RideService
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService
from tests.funding import fund_real, fund_simulated


class World:
    def __init__(self, db, redis, user_id: uuid.UUID, headers: dict):
        self.db, self.redis, self.user_id, self.headers = db, redis, user_id, headers

    def service(self) -> RideService:
        return RideService(
            RideRepository(self.db), DockRepository(self.db), VehicleRepository(self.db),
            WalletService(WalletRepository(self.db), AuditLogRepository(self.db)),
            AuditLogRepository(self.db), redis_client=self.redis,
        )

    async def dock(
        self, name: str, slots: int = 2, vehicles: int = 0, active: bool = True, demo: bool = True
    ) -> uuid.UUID:
        """Docks (and their vehicles) are DEMO by default: Stage 1 rides are
        simulated, debit SIMULATED credit, and must end at demo docks."""
        svc = DockService(DockRepository(self.db), VehicleRepository(self.db))
        dock = await svc.create_dock(
            DockCreate(name=name, location_lat=12.97, location_lng=77.59, total_slots=slots, is_demo=demo)
        )
        for _ in range(vehicles):
            slot = await DockRepository(self.db).find_free_slot(dock.id)
            await svc.add_vehicle(
                VehicleCreate(qr_code=f"qr-{uuid.uuid4()}", battery_level=100, slot_id=slot.id, is_demo=demo)
            )
        if not active:
            await DockRepository(self.db).update(dock.id, is_active=False)
        await self.db.commit()
        return dock.id

    async def fund(self, amount: float, currency: str | None = None) -> None:
        await fund_simulated(self.db, self.user_id, amount)
        if currency:
            wallet = await WalletRepository(self.db).find_by_user_id(self.user_id)
            wallet.currency = currency
        await self.db.commit()

    async def fund_real(self, amount: float) -> None:
        await fund_real(self.db, self.user_id, amount)
        await self.db.commit()

    async def park_other_vehicle(self, dock_id) -> None:
        """Someone else docks at ``dock_id``: a vehicle takes a free slot
        (canonical vehicles.slot_id plus the mirror)."""
        dock = await DockRepository(self.db).find_by_id(dock_id)
        slot = await DockRepository(self.db).find_free_slot(dock_id)
        self.db.add(Vehicle(qr_code=f"qr-{uuid.uuid4()}", battery_level=100, slot_id=slot.id,
                            is_demo=dock.is_demo))
        slot.is_occupied = True
        await self.db.commit()

    async def fare(self, origin, destination, amount: str, *, active=True, currency="INR"):
        row = await DockPairFareRepository(self.db).create(
            origin, destination, Decimal(amount), currency, active
        )
        await self.db.commit()
        return row

    async def start_ride(self, dock_id):
        """Real token -> simulate-unlock flow (demo dock); returns the ACTIVE ride."""
        svc = self.service()
        token = await svc.request_ride_token(self.user_id, dock_id)
        assert token.unlock_mode == "SIMULATED"
        ride = await svc.simulate_unlock(self.user_id, token.ride_id)
        await self.db.commit()
        return ride

    # ── inspection helpers ───────────────────────────────────────────────
    async def slots(self, dock_id):
        rows = await self.db.execute(select(DockSlot).where(DockSlot.dock_id == dock_id))
        return list(rows.scalars())

    async def occupied(self, dock_id) -> int:
        return sum(1 for s in await self.slots(dock_id) if s.is_occupied)

    async def vehicle(self, vehicle_id) -> Vehicle:
        row = await self.db.execute(
            select(Vehicle).where(Vehicle.id == vehicle_id).execution_options(populate_existing=True)
        )
        return row.scalar_one()

    async def balance(self) -> float:
        row = await self.db.execute(
            select(Wallet).where(Wallet.user_id == self.user_id).execution_options(populate_existing=True)
        )
        wallet = row.scalar_one()
        return float(paise_to_rupees(wallet.real_balance_paise + wallet.simulated_balance_paise))

    async def debits(self) -> list[WalletTransaction]:
        rows = await self.db.execute(
            select(WalletTransaction).where(WalletTransaction.source == "RIDE_FARE")
        )
        return list(rows.scalars())
