"""Dock device registry (Stage 2, HW-H01).

A ``DockDevice`` is one physical ESP32-S3 gateway, bound to exactly one dock.
It authenticates with ECDSA P-256 request signatures. Only PUBLIC keys are
stored (``DeviceCredential.public_key_pem``): the private key is generated on
the device and never leaves it, so this table holds no secret material.

Device status (admin-controlled):
    PENDING  -> ACTIVE | INACTIVE | REVOKED   (registered, not yet in service)
    ACTIVE   -> INACTIVE | REVOKED            (requests accepted)
    INACTIVE -> ACTIVE | REVOKED              (temporarily refused)
    REVOKED                                   (terminal; all credentials revoked)

At most one non-revoked device per dock (``uq_dock_devices_one_live_per_dock``).

Credential status: ACTIVE -> REVOKED (terminal). Up to two ACTIVE credentials
per device, so a key can be rotated without downtime (see
docs/hardware/device-identity-and-auth.md).
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.types import GUID

DEVICE_STATUSES = ("PENDING", "ACTIVE", "INACTIVE", "REVOKED")
CREDENTIAL_STATUSES = ("ACTIVE", "REVOKED")
CREDENTIAL_ALGORITHMS = ("ECDSA_P256_SHA256",)
LIVE_DEVICE_CONDITION = "status <> 'REVOKED'"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DockDevice(Base):
    __tablename__ = "dock_devices"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'ACTIVE', 'INACTIVE', 'REVOKED')", name="ck_dock_devices_status"
        ),
        Index(
            "uq_dock_devices_one_live_per_dock",
            "dock_id",
            unique=True,
            postgresql_where=text(LIVE_DEVICE_CONDITION),
            sqlite_where=text(LIVE_DEVICE_CONDITION),
        ),
        UniqueConstraint("hardware_serial", name="uq_dock_devices_hardware_serial"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        GUID, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    dock_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("docks.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # Informational hardware identifier (e.g. eFuse MAC). Never proof of identity.
    hardware_serial: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="PENDING", server_default="PENDING"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, server_default=text("now()"), onupdate=_utcnow
    )
    activated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DeviceCredential(Base):
    __tablename__ = "device_credentials"
    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE', 'REVOKED')", name="ck_device_credentials_status"),
        CheckConstraint("algorithm IN ('ECDSA_P256_SHA256')", name="ck_device_credentials_algorithm"),
        CheckConstraint(
            "(status = 'REVOKED') = (revoked_at IS NOT NULL)", name="ck_device_credentials_revoked_at"
        ),
        Index("ix_device_credentials_device_status", "device_id", "status"),
        UniqueConstraint("key_id", name="uq_device_credentials_key_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        GUID, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("dock_devices.id", ondelete="RESTRICT"), nullable=False
    )
    # Lowercase hex SHA-256 of the DER SubjectPublicKeyInfo. Sent by the device
    # in X-Velo-Key-Id; it names a key, it does not prove anything by itself.
    key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # PUBLIC key only (PEM SubjectPublicKeyInfo). Not a secret.
    public_key_pem: Mapped[str] = mapped_column(Text, nullable=False)
    algorithm: Mapped[str] = mapped_column(
        String(32), nullable=False, default="ECDSA_P256_SHA256", server_default="ECDSA_P256_SHA256"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ACTIVE", server_default="ACTIVE"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, server_default=text("now()")
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
