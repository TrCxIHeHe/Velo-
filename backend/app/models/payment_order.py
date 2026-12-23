import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.types import GUID


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class PaymentOrder(Base):
    """A wallet top-up order.

    Stage 1 creates only ``provider=SIMULATED`` orders (demo credit, never
    real money). An order credits the wallet at most once: crediting sets
    ``status=CREDITED`` and links the single ledger row through the UNIQUE
    ``wallet_transaction_id``.

    status: PENDING -> CREDITED | EXPIRED | CANCELLED
    """

    __tablename__ = "payment_orders"
    __table_args__ = (
        CheckConstraint("provider IN ('SIMULATED', 'RAZORPAY')", name="ck_payment_orders_provider"),
        CheckConstraint("amount_paise > 0", name="ck_payment_orders_amount_positive"),
        CheckConstraint(
            "status IN ('PENDING', 'CREDITED', 'EXPIRED', 'CANCELLED')",
            name="ck_payment_orders_status",
        ),
        Index("ix_payment_orders_user_created", "user_id", "created_at"),
        UniqueConstraint("wallet_transaction_id", name="uq_payment_orders_wallet_transaction_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        GUID, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR", server_default="INR")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="PENDING", server_default="PENDING"
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    credited_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    wallet_transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey("wallet_transactions.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, server_default=text("now()"), onupdate=_utcnow
    )
