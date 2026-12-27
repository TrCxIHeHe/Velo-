"""Pilot analytics tables. Ride and signup facts are NOT copied here: metrics
read ``rides`` and ``users`` directly. These tables hold only what the product
does not already record."""
import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import naive_utcnow
from app.database import Base
from app.types import GUID

CAMPUSES = ("BMSCE", "OTHER")
SOURCES = ("PEER_REFERRAL", "DOCK_OBSERVED", "WHATSAPP_GROUP", "CAMPUS_EVENT", "PAID_AD", "OTHER")
VERIFICATION = ("PENDING", "VERIFIED", "REJECTED")
CHANNELS = ("WHATSAPP", "PUSH", "IN_APP", "SMS", "IN_PERSON")
EVIDENCE = ("SENT", "DELIVERED", "READ")  # weakest first


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime, nullable=False, default=naive_utcnow, server_default=text("now()"))


class AnalyticsPilot(Base):
    __tablename__ = "analytics_pilots"
    __table_args__ = (
        CheckConstraint("dock_a_id <> dock_b_id", name="ck_analytics_pilot_docks"),
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="ck_analytics_pilot_dates"),
        CheckConstraint("signup_open_date <= start_date", name="ck_analytics_pilot_signup_open"),
        CheckConstraint("lookback_hours BETWEEN 1 AND 168", name="ck_analytics_pilot_lookback"),
        Index(
            "uq_analytics_one_active_pilot", "is_active", unique=True,
            postgresql_where=text("is_active"), sqlite_where=text("is_active"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    dock_a_id: Mapped[uuid.UUID] = mapped_column(GUID, ForeignKey("docks.id", ondelete="RESTRICT"), nullable=False)
    dock_b_id: Mapped[uuid.UUID] = mapped_column(GUID, ForeignKey("docks.id", ondelete="RESTRICT"), nullable=False)
    signup_open_date: Mapped[date] = mapped_column(Date, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    lookback_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=24, server_default="24")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    created_at: Mapped[datetime] = _created_at()


class AnalyticsRider(Base):
    """One row per enrolled rider: campus and first-touch acquisition source."""

    __tablename__ = "analytics_riders"
    __table_args__ = (
        CheckConstraint(_in("campus", CAMPUSES), name="ck_analytics_rider_campus"),
        CheckConstraint(_in("source", SOURCES), name="ck_analytics_rider_source"),
        CheckConstraint(_in("verification", VERIFICATION), name="ck_analytics_rider_verification"),
        CheckConstraint(
            "(source = 'PEER_REFERRAL') = (referred_by IS NOT NULL)", name="ck_analytics_rider_referrer"
        ),
        CheckConstraint("referred_by IS NULL OR referred_by <> user_id", name="ck_analytics_rider_no_self"),
        UniqueConstraint("referral_code", name="uq_analytics_rider_code"),
    )

    pilot_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("analytics_pilots.id", ondelete="RESTRICT"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(GUID, ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True)
    campus: Mapped[str] = mapped_column(String(10), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    referred_by: Mapped[uuid.UUID | None] = mapped_column(
        GUID, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    referral_code: Mapped[str] = mapped_column(String(8), nullable=False)
    verification: Mapped[str] = mapped_column(String(10), nullable=False, default="PENDING", server_default="PENDING")
    is_test: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    captured_at: Mapped[datetime] = _created_at()


class AnalyticsPrompt(Base):
    """A reminder or offer sent to riders. ``user_id`` NULL means a broadcast
    that reached every enrolled rider (for example a WhatsApp group post)."""

    __tablename__ = "analytics_prompts"
    __table_args__ = (
        CheckConstraint(_in("channel", CHANNELS), name="ck_analytics_prompt_channel"),
        CheckConstraint(_in("evidence", EVIDENCE), name="ck_analytics_prompt_evidence"),
        UniqueConstraint("pilot_id", "dedupe_key", name="uq_analytics_prompt_dedupe"),
        Index("ix_analytics_prompts_lookup", "pilot_id", "sent_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    pilot_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("analytics_pilots.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    channel: Mapped[str] = mapped_column(String(10), nullable=False)
    evidence: Mapped[str] = mapped_column(String(10), nullable=False)
    campaign: Mapped[str] = mapped_column(String(100), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)  # naive UTC
    dedupe_key: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class AnalyticsAttestedDay(Base):
    """An operator's statement that every prompt sent on this IST date (on any
    channel, possibly none) has been logged."""

    __tablename__ = "analytics_attested_days"

    pilot_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("analytics_pilots.id", ondelete="RESTRICT"), primary_key=True
    )
    local_date: Mapped[date] = mapped_column(Date, primary_key=True)
    attested_by: Mapped[str] = mapped_column(String(100), nullable=False)
    attested_at: Mapped[datetime] = _created_at()
