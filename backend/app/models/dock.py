import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.types import GUID


class Dock(Base):
    """Physical dock station containing one or more slots."""
    __tablename__ = "docks"

    id: Mapped[uuid.UUID] = mapped_column(
        GUID, primary_key=True, default=uuid.uuid4,
        server_default=text("gen_random_uuid()")
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    location_lat: Mapped[float] = mapped_column(Float, nullable=False)
    location_lng: Mapped[float] = mapped_column(Float, nullable=False)
    address: Mapped[str | None] = mapped_column(String(512), nullable=True)
    total_slots: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    # Demo docks hold only demo vehicles and support only simulated rides.
    # Admin-only; changed only while the dock is empty (see reclassification).
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("now()"), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    slots: Mapped[list["DockSlot"]] = relationship("DockSlot", back_populates="dock", lazy="noload")


class DockSlot(Base):
    """Individual slot within a dock. Holds zero or one vehicle.

    Canonical occupancy is ``vehicles.slot_id`` (UNIQUE). ``is_occupied`` is a
    compatibility mirror written only by the slot helpers in
    ``DockRepository`` in the same transaction.
    """
    __tablename__ = "dock_slots"
    __table_args__ = (UniqueConstraint("dock_id", "slot_number", name="uq_dock_slots_dock_slot_number"),)

    id: Mapped[uuid.UUID] = mapped_column(
        GUID, primary_key=True, default=uuid.uuid4,
        server_default=text("gen_random_uuid()")
    )
    dock_id: Mapped[uuid.UUID] = mapped_column(GUID, ForeignKey("docks.id", ondelete="CASCADE"), nullable=False, index=True)
    slot_number: Mapped[int] = mapped_column(Integer, nullable=False)
    is_occupied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("now()")
    )

    dock: Mapped["Dock"] = relationship("Dock", back_populates="slots", lazy="noload")
    vehicle: Mapped["Vehicle"] = relationship("Vehicle", back_populates="slot", uselist=False, lazy="noload")


class Vehicle(Base):
    """Scooter/bike. Lives in exactly one dock slot when docked."""
    __tablename__ = "vehicles"
    __table_args__ = (
        CheckConstraint("status IN ('AVAILABLE', 'IN_RIDE', 'MAINTENANCE')", name="ck_vehicles_status"),
        CheckConstraint("battery_level >= 0 AND battery_level <= 100", name="ck_vehicles_battery_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        GUID, primary_key=True, default=uuid.uuid4,
        server_default=text("gen_random_uuid()")
    )
    qr_code: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    vehicle_type: Mapped[str] = mapped_column(String(50), nullable=False, default="SCOOTER")
    battery_level: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    # status: AVAILABLE | IN_RIDE | MAINTENANCE
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="AVAILABLE", server_default="AVAILABLE")
    # Must equal the is_demo of any dock it is placed in. Admin-only.
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    slot_id: Mapped[uuid.UUID | None] = mapped_column(GUID, ForeignKey("dock_slots.id", ondelete="SET NULL"), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("now()"), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    slot: Mapped["DockSlot"] = relationship("DockSlot", back_populates="vehicle", lazy="noload")
