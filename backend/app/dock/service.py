"""Docks and vehicles (admin writes) with Stage 1 inventory classes.

* ``is_demo`` docks hold only ``is_demo`` vehicles (and vice versa): a
  mixed-class placement is refused (409 INVENTORY_CLASS_MISMATCH).
* Reclassification never cascades. A dock changes class only while it holds
  no vehicle and no PENDING/ACTIVE ride starts or ends there; a vehicle only
  while undocked and not in an open ride (409 *_RECLASSIFY_CONFLICT).
* Lock protocol: reclassifying a dock takes it FOR UPDATE, which waits for
  every token request / activation / end / placement holding it FOR SHARE.
  Vehicle reclassification takes the vehicle FOR UPDATE; placement takes the
  vehicle FOR UPDATE after the dock, so the two serialise on the vehicle row.
"""
import uuid

from app.audit.repository import AuditLogRepository
from app.core.exceptions import (
    DockNotFoundError,
    DockReclassifyConflictError,
    VehicleReclassifyConflictError,
)
from app.dock.repository import DockRepository, VehicleRepository
from app.dock.schemas import (
    DockCreate,
    DockDetailResponse,
    DockResponse,
    DockUpdate,
    SlotResponse,
    VehicleCreate,
    VehicleResponse,
    VehicleStatusUpdate,
)


class VehicleNotFoundError(DockNotFoundError):
    code = "VEHICLE_NOT_FOUND"

    def _default_message(self) -> str:
        return "Vehicle not found."


def _dock_to_response(dock, available_slots: int = 0) -> DockResponse:
    return DockResponse(
        id=dock.id,
        name=dock.name,
        location_lat=dock.location_lat,
        location_lng=dock.location_lng,
        address=dock.address,
        total_slots=dock.total_slots,
        is_active=dock.is_active,
        is_demo=dock.is_demo,
        available_slots=available_slots,
        created_at=dock.created_at,
    )


class DockService:
    def __init__(
        self, dock_repo: DockRepository, vehicle_repo: VehicleRepository,
        audit_repo: AuditLogRepository | None = None, actor_id: uuid.UUID | None = None,
    ) -> None:
        self.dock_repo = dock_repo
        self.vehicle_repo = vehicle_repo
        self.audit_repo = audit_repo
        self.actor_id = actor_id

    async def _audit(self, action: str, resource_type: str, resource_id, meta: str) -> None:
        if self.audit_repo is not None:
            await self.audit_repo.log(self.actor_id, action, resource_type, str(resource_id), meta)

    async def create_dock(self, data: DockCreate) -> DockResponse:
        dock = await self.dock_repo.create(
            data.name, data.location_lat, data.location_lng, data.total_slots, data.address,
            is_demo=data.is_demo,
        )
        return _dock_to_response(dock, available_slots=dock.total_slots)

    async def get_dock(self, dock_id: uuid.UUID) -> DockDetailResponse:
        dock = await self.dock_repo.find_by_id_with_slots(dock_id)
        if not dock:
            raise DockNotFoundError()
        available = await self.dock_repo.count_available_slots(dock_id)
        base = _dock_to_response(dock, available)
        return DockDetailResponse(
            **base.model_dump(),
            slots=[SlotResponse.model_validate(s) for s in sorted(dock.slots, key=lambda s: s.slot_number)],
        )

    async def list_docks(self, active_only: bool = True) -> list[DockResponse]:
        docks = await (self.dock_repo.list_active() if active_only else self.dock_repo.list_all())
        return [_dock_to_response(d, await self.dock_repo.count_available_slots(d.id)) for d in docks]

    async def update_dock(self, dock_id: uuid.UUID, data: DockUpdate) -> DockResponse:
        updates = data.model_dump(exclude_none=True)
        reclassify = "is_demo" in updates
        # Reclassification locks the dock FOR UPDATE (blocks FOR SHARE holders).
        dock = await (self.dock_repo.find_by_id_for_update(dock_id) if reclassify
                      else self.dock_repo.find_by_id(dock_id))
        if not dock:
            raise DockNotFoundError()
        if reclassify and updates["is_demo"] != dock.is_demo:
            if await self.dock_repo.count_vehicles_in_dock(dock_id) or await self.dock_repo.has_open_rides(dock_id):
                raise DockReclassifyConflictError()
            await self._audit("DOCK_RECLASSIFIED", "dock", dock_id, f"is_demo={updates['is_demo']}")
        if updates:
            dock = await self.dock_repo.update(dock_id, **updates)
        return _dock_to_response(dock, await self.dock_repo.count_available_slots(dock_id))

    async def add_vehicle(self, data: VehicleCreate) -> VehicleResponse:
        """Admin add vehicle: insert undocked, then place_vehicle (dock S →
        vehicle U → slot U, canonical + class checks, mirror)."""
        vehicle = await self.vehicle_repo.create(
            data.qr_code, data.vehicle_type, data.battery_level, is_demo=data.is_demo
        )
        if data.slot_id:
            vehicle = await self.dock_repo.place_vehicle(vehicle.id, data.slot_id)
        return VehicleResponse.model_validate(vehicle)

    async def update_vehicle(self, vehicle_id: uuid.UUID, data: VehicleStatusUpdate) -> VehicleResponse:
        updates = data.model_dump(exclude_none=True)
        vehicle = await self.vehicle_repo.find_by_id_for_update(vehicle_id)
        if not vehicle:
            raise VehicleNotFoundError()
        if "is_demo" in updates and updates["is_demo"] != vehicle.is_demo:
            if vehicle.slot_id is not None or await self.vehicle_repo.has_open_ride(vehicle_id):
                raise VehicleReclassifyConflictError()
            await self._audit("VEHICLE_RECLASSIFIED", "vehicle", vehicle_id, f"is_demo={updates['is_demo']}")
        if updates:
            vehicle = await self.vehicle_repo.update_vehicle(vehicle_id, **updates)
        return VehicleResponse.model_validate(vehicle)

    async def list_vehicles(self, skip: int = 0, limit: int = 100) -> list[VehicleResponse]:
        vehicles = await self.vehicle_repo.list_all(skip, limit)
        return [VehicleResponse.model_validate(v) for v in vehicles]
