from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.timeutil import UTCDateTime

VehicleStatus = Literal["AVAILABLE", "IN_RIDE", "MAINTENANCE"]


class DockCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    location_lat: float
    location_lng: float
    address: str | None = None
    total_slots: int = Field(default=10, ge=1, le=100)
    # Demo docks hold only demo vehicles and support only simulated rides.
    is_demo: bool = False


class DockUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    location_lat: float | None = None
    location_lng: float | None = None
    address: str | None = None
    is_active: bool | None = None
    # Reclassification: only while the dock holds no vehicles and no open
    # rides start or end there (409 DOCK_RECLASSIFY_CONFLICT otherwise).
    is_demo: bool | None = None


class VehicleCreate(BaseModel):
    qr_code: str = Field(..., min_length=1, max_length=128)
    vehicle_type: str = Field(default="SCOOTER")
    battery_level: int = Field(default=100, ge=0, le=100)
    slot_id: UUID | None = None
    # Must equal the target dock's is_demo (409 INVENTORY_CLASS_MISMATCH).
    is_demo: bool = False


class VehicleStatusUpdate(BaseModel):
    battery_level: int | None = Field(default=None, ge=0, le=100)
    status: VehicleStatus | None = None
    # Reclassification: only while undocked and not in an open ride.
    is_demo: bool | None = None


class SlotResponse(BaseModel):
    id: UUID
    slot_number: int
    is_occupied: bool
    model_config = {"from_attributes": True}


class VehicleResponse(BaseModel):
    id: UUID
    qr_code: str
    vehicle_type: str
    battery_level: int
    status: str
    slot_id: UUID | None
    is_demo: bool = False
    model_config = {"from_attributes": True}


class DockResponse(BaseModel):
    id: UUID
    name: str
    location_lat: float
    location_lng: float
    address: str | None
    total_slots: int
    is_active: bool
    is_demo: bool = False
    available_slots: int = 0
    created_at: UTCDateTime
    model_config = {"from_attributes": True}


class DockDetailResponse(DockResponse):
    slots: list[SlotResponse] = []
