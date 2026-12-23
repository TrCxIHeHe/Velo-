import uuid
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.devices.keys import MAX_PUBLIC_KEY_PEM_CHARS


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


class DeviceRegisterRequest(BaseModel):
    dock_id: uuid.UUID
    name: str = Field(min_length=1, max_length=128)
    hardware_serial: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9:._-]+$"
    )
    # Optional: the first credential can also be added later.
    public_key_pem: str | None = Field(default=None, max_length=MAX_PUBLIC_KEY_PEM_CHARS)


class CredentialCreateRequest(BaseModel):
    public_key_pem: str = Field(max_length=MAX_PUBLIC_KEY_PEM_CHARS)
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def _normalize_expiry(cls, value: datetime | None) -> datetime | None:
        return _naive_utc(value)


class CredentialResponse(BaseModel):
    """Public metadata only. The public key itself is not echoed; key_id names it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    key_id: str
    algorithm: str
    status: str
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None


class DeviceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    dock_id: uuid.UUID
    name: str
    hardware_serial: str | None
    status: str
    created_at: datetime
    updated_at: datetime
    activated_at: datetime | None
    deactivated_at: datetime | None
    revoked_at: datetime | None
    last_seen_at: datetime | None
    credentials: list[CredentialResponse] = []
