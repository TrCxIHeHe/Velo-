import logging
import uuid

from sqlalchemy import exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.core.exceptions import (
    InventoryClassMismatchError,
    SlotNotFoundError,
    SlotOccupiedError,
)
from app.models.dock import Dock, DockSlot, Vehicle
from app.models.ride import Ride

logger = logging.getLogger(__name__)
OPEN_RIDE_STATUSES = ("PENDING", "ACTIVE")


def _slot_is_free():
    """Canonical: a slot is free when no vehicle has that slot_id.
    (dock_slots.is_occupied is only a mirror kept in step.)"""
    return ~exists(select(Vehicle.id).where(Vehicle.slot_id == DockSlot.id))


class DockRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self, name: str, lat: float, lng: float, total_slots: int, address: str | None = None,
        is_demo: bool = False,
    ) -> Dock:
        dock = Dock(name=name, location_lat=lat, location_lng=lng, total_slots=total_slots, address=address,
                    is_demo=is_demo)
        self.session.add(dock)
        await self.session.flush()

        for i in range(1, total_slots + 1):
            self.session.add(DockSlot(dock_id=dock.id, slot_number=i))
        await self.session.flush()
        return dock

    async def find_by_id(self, dock_id: uuid.UUID) -> Dock | None:
        result = await self.session.execute(select(Dock).where(Dock.id == dock_id))
        return result.scalar_one_or_none()

    async def find_by_id_for_share(self, dock_id: uuid.UUID) -> Dock | None:
        """``FOR SHARE``: blocks a concurrent reclassification (which takes the
        dock FOR UPDATE) until this transaction ends. No-op on SQLite."""
        result = await self.session.execute(
            select(Dock).where(Dock.id == dock_id).with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def find_by_id_for_update(self, dock_id: uuid.UUID) -> Dock | None:
        result = await self.session.execute(
            select(Dock).where(Dock.id == dock_id).with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def find_by_id_with_slots(self, dock_id: uuid.UUID) -> Dock | None:
        result = await self.session.execute(
            select(Dock)
            .where(Dock.id == dock_id)
            .options(selectinload(Dock.slots))
        )
        return result.scalar_one_or_none()

    async def list_active(self) -> list[Dock]:
        result = await self.session.execute(select(Dock).where(Dock.is_active.is_(True)).order_by(Dock.name))
        return list(result.scalars())

    async def list_all(self, skip: int = 0, limit: int = 100) -> list[Dock]:
        result = await self.session.execute(select(Dock).order_by(Dock.name).offset(skip).limit(limit))
        return list(result.scalars())

    async def update(self, dock_id: uuid.UUID, **kwargs) -> Dock | None:
        await self.session.execute(update(Dock).where(Dock.id == dock_id).values(**kwargs))
        await self.session.flush()
        return await self.find_by_id(dock_id)

    async def count_available_slots(self, dock_id: uuid.UUID) -> int:
        result = await self.session.execute(
            select(func.count()).select_from(DockSlot).where(DockSlot.dock_id == dock_id, _slot_is_free())
        )
        return result.scalar_one()

    async def find_free_slot(self, dock_id: uuid.UUID) -> DockSlot | None:
        """Lock (FOR UPDATE OF dock_slots SKIP LOCKED) a canonically free slot."""
        result = await self.session.execute(
            select(DockSlot)
            .where(DockSlot.dock_id == dock_id, _slot_is_free())
            .order_by(DockSlot.slot_number)
            .limit(1)
            .with_for_update(of=DockSlot, skip_locked=True)
        )
        return result.scalar_one_or_none()

    async def lock_slot(self, slot_id: uuid.UUID) -> DockSlot | None:
        result = await self.session.execute(
            select(DockSlot).where(DockSlot.id == slot_id).with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    # ── Slot helpers: the ONLY writers of vehicles.slot_id / is_occupied ──
    # Canonical occupancy is vehicles.slot_id (UNIQUE); dock_slots.is_occupied
    # mirrors it in the same transaction. Lock order: dock S → vehicle U → slot U.
    async def place_vehicle(self, vehicle_id: uuid.UUID, slot_id: uuid.UUID) -> Vehicle:
        located = await self.session.get(DockSlot, slot_id)
        if located is None:
            raise SlotNotFoundError()
        dock = await self.find_by_id_for_share(located.dock_id)
        vehicle = await VehicleRepository(self.session).find_by_id_for_update(vehicle_id)
        slot = await self.lock_slot(slot_id)
        if vehicle is None or slot is None:
            raise SlotNotFoundError()
        return await self.place_locked(vehicle, slot, dock)

    async def place_locked(self, vehicle: Vehicle, slot: DockSlot, dock: Dock) -> Vehicle:
        """Caller already holds dock S, vehicle U and slot U."""
        taken = await self.session.execute(
            select(Vehicle.id).where(Vehicle.slot_id == slot.id, Vehicle.id != vehicle.id)
        )
        if taken.first() is not None:
            raise SlotOccupiedError()
        if bool(vehicle.is_demo) != bool(dock.is_demo):
            raise InventoryClassMismatchError()
        if slot.is_occupied:
            logger.warning("slot %s mirror said occupied but no vehicle held it; corrected", slot.id)
        await self.session.execute(update(Vehicle).where(Vehicle.id == vehicle.id).values(slot_id=slot.id))
        await self.set_slot_mirror(slot.id, True)
        vehicle.slot_id = slot.id
        return vehicle

    async def remove_vehicle(self, vehicle_id: uuid.UUID) -> Vehicle | None:
        current = await self.session.get(Vehicle, vehicle_id)
        if current is None or current.slot_id is None:
            return current
        located = await self.session.get(DockSlot, current.slot_id)
        if located is not None:
            await self.find_by_id_for_share(located.dock_id)
        vehicle = await VehicleRepository(self.session).find_by_id_for_update(vehicle_id)
        if vehicle.slot_id is None:
            return vehicle
        slot_id = vehicle.slot_id
        await self.lock_slot(slot_id)
        return await self.remove_locked(vehicle, slot_id)

    async def remove_locked(self, vehicle: Vehicle, slot_id: uuid.UUID) -> Vehicle:
        """Caller already holds (dock S,) vehicle U and slot U."""
        await self.session.execute(update(Vehicle).where(Vehicle.id == vehicle.id).values(slot_id=None))
        await self.set_slot_mirror(slot_id, False)
        vehicle.slot_id = None
        return vehicle

    async def count_vehicles_in_dock(self, dock_id: uuid.UUID) -> int:
        result = await self.session.execute(
            select(func.count()).select_from(Vehicle).join(DockSlot, Vehicle.slot_id == DockSlot.id)
            .where(DockSlot.dock_id == dock_id)
        )
        return result.scalar_one()

    async def has_open_rides(self, dock_id: uuid.UUID) -> bool:
        result = await self.session.execute(
            select(Ride.id).where(
                Ride.status.in_(OPEN_RIDE_STATUSES),
                (Ride.start_dock_id == dock_id) | (Ride.planned_end_dock_id == dock_id),
            ).limit(1)
        )
        return result.first() is not None

    async def resync_slot_mirror(self, slot_id: uuid.UUID) -> None:
        """Set the mirror from the canonical relation (tooling/seed use)."""
        held = await self.session.execute(select(Vehicle.id).where(Vehicle.slot_id == slot_id))
        await self.set_slot_mirror(slot_id, held.first() is not None)

    async def set_slot_mirror(self, slot_id: uuid.UUID, occupied: bool) -> None:
        """Compatibility mirror of the canonical vehicles.slot_id; written only
        in the same transaction as the canonical change."""
        await self.session.execute(update(DockSlot).where(DockSlot.id == slot_id).values(is_occupied=occupied))
        await self.session.flush()




    async def count_docks(self) -> int:
        result = await self.session.execute(select(func.count()).select_from(Dock))
        return result.scalar_one()

    async def count_all_slots(self) -> int:
        result = await self.session.execute(select(func.count()).select_from(DockSlot))
        return result.scalar_one()

    async def count_occupied_slots(self) -> int:
        """Canonical: slots held by a vehicle (never the mirror)."""
        result = await self.session.execute(
            select(func.count()).select_from(Vehicle).where(Vehicle.slot_id.is_not(None))
        )
        return result.scalar_one()


class VehicleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self, qr_code: str, vehicle_type: str, battery_level: int, *, is_demo: bool = False
    ) -> Vehicle:
        """Insert an undocked vehicle; dock it with DockRepository.place_vehicle."""
        vehicle = Vehicle(qr_code=qr_code, vehicle_type=vehicle_type, battery_level=battery_level,
                          is_demo=is_demo, slot_id=None)
        self.session.add(vehicle)
        await self.session.flush()
        return vehicle

    async def find_by_id(self, vehicle_id: uuid.UUID) -> Vehicle | None:
        result = await self.session.execute(select(Vehicle).where(Vehicle.id == vehicle_id))
        return result.scalar_one_or_none()

    async def find_by_id_for_update(self, vehicle_id: uuid.UUID) -> Vehicle | None:
        result = await self.session.execute(
            select(Vehicle).where(Vehicle.id == vehicle_id).with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def find_available_in_dock(
        self, dock_id: uuid.UUID, *, is_demo: bool, lock: bool = True
    ) -> Vehicle | None:
        """An available vehicle docked in ``dock_id`` whose class matches the
        dock (``is_demo``). With ``lock`` (activation): FOR UPDATE OF vehicles
        SKIP LOCKED. Without (token request): a plain availability read."""
        query = (
            select(Vehicle)
            .join(DockSlot, Vehicle.slot_id == DockSlot.id)
            .where(
                DockSlot.dock_id == dock_id,
                Vehicle.status == "AVAILABLE",
                Vehicle.is_demo.is_(is_demo),
                Vehicle.battery_level >= settings.VEHICLE_BATTERY_MIN_THRESHOLD,
            )
            .order_by(DockSlot.slot_number)
            .limit(1)
            .execution_options(populate_existing=True)
        )
        if lock:
            query = query.with_for_update(of=Vehicle, skip_locked=True)
        return (await self.session.execute(query)).scalar_one_or_none()

    async def has_open_ride(self, vehicle_id: uuid.UUID) -> bool:
        result = await self.session.execute(
            select(Ride.id).where(Ride.vehicle_id == vehicle_id, Ride.status.in_(OPEN_RIDE_STATUSES)).limit(1)
        )
        return result.first() is not None

    async def set_status(self, vehicle_id: uuid.UUID, status: str) -> None:
        await self.session.execute(update(Vehicle).where(Vehicle.id == vehicle_id).values(status=status))
        await self.session.flush()


    async def update_vehicle(self, vehicle_id: uuid.UUID, **kwargs) -> Vehicle | None:
        if "slot_id" in kwargs:
            raise ValueError("slot_id is written only by DockRepository.place_vehicle/remove_vehicle")
        await self.session.execute(update(Vehicle).where(Vehicle.id == vehicle_id).values(**kwargs))
        await self.session.flush()
        return await self.find_by_id(vehicle_id)

    async def list_all(self, skip: int = 0, limit: int = 100) -> list[Vehicle]:
        result = await self.session.execute(select(Vehicle).order_by(Vehicle.vehicle_type).offset(skip).limit(limit))
        return list(result.scalars())
