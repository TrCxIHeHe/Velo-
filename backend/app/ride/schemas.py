from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, model_validator

from app.core.money import paise_to_rupees, to_paise
from app.core.timeutil import UTCDateTime


class RequestRideTokenRequest(BaseModel):
    dock_id: UUID
    destination_dock_id: UUID | None = None


class PreRideFareQuoteRequest(BaseModel):
    origin_dock_id: UUID
    destination_dock_id: UUID


class ConfirmRideRequest(BaseModel):
    ride_token: str
    dock_id: UUID


class EndRideRequest(BaseModel):
    dock_id: UUID


class AcceptFareQuoteRequest(BaseModel):
    destination_dock_id: UUID


class RideTokenResponse(BaseModel):
    ride_token: str
    ride_id: UUID
    expires_in_seconds: int
    # SIMULATED: demo dock; the owner calls POST /rides/{id}/simulate-unlock.
    # HARDWARE: the dock scans the QR (disabled in Stage 1 deployments).
    unlock_mode: Literal["SIMULATED", "HARDWARE"]


class RideResponse(BaseModel):
    id: UUID
    user_id: UUID
    vehicle_id: UUID | None
    start_dock_id: UUID
    end_dock_id: UUID | None
    planned_end_dock_id: UUID | None = None
    status: str
    started_at: UTCDateTime | None
    ended_at: UTCDateTime | None
    duration_seconds: int | None
    fare_amount: float | None
    fare_paise: int | None = None
    fare_currency: str
    accepted_fare_amount: float | None = None
    accepted_fare_paise: int | None = None
    accepted_fare_currency: str | None = None
    accepted_pricing_strategy: str | None = None
    accepted_pricing_reference_id: UUID | None = None
    pricing_strategy: str | None = None
    pricing_reference_id: UUID | None = None
    # HARDWARE | SIMULATED | LEGACY; null while PENDING / never activated.
    activation_source: str | None = None
    created_at: UTCDateTime
    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def _paise_fields(self) -> "RideResponse":
        # Paise is authoritative; the legacy rupee field is derived from it.
        if self.fare_paise is not None:
            self.fare_amount = float(paise_to_rupees(self.fare_paise))
        if self.accepted_fare_amount is not None and self.accepted_fare_paise is None:
            self.accepted_fare_paise = to_paise(Decimal(str(self.accepted_fare_amount)))
        return self


class RideListResponse(BaseModel):
    items: list[RideResponse]
    total: int
