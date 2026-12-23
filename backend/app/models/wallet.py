import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.types import GUID

FUND_REAL = "REAL"
FUND_SIMULATED = "SIMULATED"
FUND_TYPES = (FUND_REAL, FUND_SIMULATED)


LEDGER_SOURCES = (
    "TOPUP", "RIDE_FARE", "REFUND", "ADMIN_ADJUSTMENT", "SIMULATED_TOPUP", "LEGACY_OPENING_BALANCE",
    "LEGACY_TOPUP",  # pre-Stage-1 top-ups (unverified), relabelled by migration 20261212_0002
)


class Wallet(Base):
    """One wallet per user, holding two isolated funds in integer paise.

    * ``real_balance_paise``: real money. Stays 0 until real payments are
      enabled (Stage 3); debited only by hardware-activated rides.
    * ``simulated_balance_paise``: demo credit (simulated top-ups and every
      pre-Stage-1 balance). Never real money; never pays for a real ride.

    There is no fallback or cross-subsidy between the two funds. The
    aggregate is for display only. ``balance`` (Float) is the legacy column,
    kept (nullable) until the deferred contract migration drops it.
    """
    __tablename__ = "wallets"
    __table_args__ = (
        CheckConstraint("real_balance_paise >= 0", name="ck_wallets_real_nonnegative"),
        CheckConstraint("simulated_balance_paise >= 0", name="ck_wallets_simulated_nonnegative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        GUID, primary_key=True, default=uuid.uuid4,
        server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    real_balance_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    simulated_balance_paise: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    # Legacy Float rupees (expand/contract): no longer authoritative.
    balance: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0, server_default="0")
    currency: Mapped[str] = mapped_column(String(10), nullable=False, default="INR", server_default="INR")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("now()"), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    user: Mapped["User"] = relationship("User", back_populates="wallet", lazy="noload")
    transactions: Mapped[list["WalletTransaction"]] = relationship(
        "WalletTransaction", back_populates="wallet", lazy="noload"
    )


class WalletTransaction(Base):
    """One immutable ledger row.

    type: CREDIT | DEBIT
    source: TOPUP | RIDE_FARE | REFUND | ADMIN_ADJUSTMENT | SIMULATED_TOPUP |
            LEGACY_OPENING_BALANCE
    fund_type: REAL | SIMULATED (the fund this row moved)
    balance_after_paise: the wallet AGGREGATE after this row (the meaning the
        legacy ``balance_after`` always had); fund_balance_after_paise: the
        moved fund's balance after this row.
    """
    __tablename__ = "wallet_transactions"
    __table_args__ = (
        UniqueConstraint("reference_id", name="uq_wallet_txn_reference"),
        CheckConstraint("amount > 0", name="ck_wallet_txn_amount_positive"),  # legacy Float
        # Mirrors migration 20261212_0003.
        CheckConstraint("type IN ('CREDIT', 'DEBIT')", name="ck_wallet_txn_type"),
        CheckConstraint(
            "source IN (" + ", ".join(f"'{s}'" for s in LEDGER_SOURCES) + ")", name="ck_wallet_txn_source"
        ),
        CheckConstraint("fund_type IN ('REAL', 'SIMULATED')", name="ck_wallet_txn_fund_type"),
        CheckConstraint("amount_paise > 0", name="ck_wallet_txn_amount_paise_positive"),
        CheckConstraint(
            "source <> 'SIMULATED_TOPUP' OR fund_type = 'SIMULATED'", name="ck_wallet_txn_simulated_topup_fund"
        ),
        CheckConstraint("source <> 'TOPUP' OR fund_type = 'REAL'", name="ck_wallet_txn_topup_fund"),
        CheckConstraint(
            "source <> 'LEGACY_OPENING_BALANCE' OR fund_type = 'SIMULATED'",
            name="ck_wallet_txn_legacy_opening_fund",
        ),
        CheckConstraint(
            "source <> 'LEGACY_TOPUP' OR fund_type = 'SIMULATED'", name="ck_wallet_txn_legacy_topup_fund"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        GUID, primary_key=True, default=uuid.uuid4,
        server_default=text("gen_random_uuid()")
    )
    wallet_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("wallets.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    type: Mapped[str] = mapped_column(String(10), nullable=False)   # CREDIT | DEBIT
    source: Mapped[str] = mapped_column(String(30), nullable=False)  # TOPUP | RIDE_FARE | REFUND | ADMIN_ADJUSTMENT
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fund_balance_after_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fund_type: Mapped[str] = mapped_column(String(10), nullable=False)
    # Legacy Float rupees (expand/contract): no longer authoritative.
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    balance_after: Mapped[float | None] = mapped_column(Float, nullable=True)
    reference_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("now()")
    )

    wallet: Mapped["Wallet"] = relationship("Wallet", back_populates="transactions", lazy="noload")
