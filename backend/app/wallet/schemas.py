from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, StrictInt, model_validator

from app.core.money import paise_to_rupees
from app.core.timeutil import UTCDateTime

FundType = Literal["REAL", "SIMULATED"]


def _rupees(paise: int) -> float:
    """Legacy rupee field, derived exactly from paise (<= 2 decimals)."""
    return float(paise_to_rupees(paise))


class AdminAdjustRequest(BaseModel):
    """Admin credit/debit of ONE explicit fund.

    Give the amount as ``amount_paise`` (signed integer) or as legacy
    ``amount`` (signed rupees, at most 2 decimal places), never both.
    Positive credits, negative debits. ``fund_type=REAL`` is refused until
    real payments are enabled (409 WALLET_REAL_FUNDS_DISABLED, audited).
    """

    user_id: UUID
    fund_type: FundType
    amount_paise: StrictInt | None = None
    amount: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    reference_id: str = Field(..., min_length=1, max_length=128)
    note: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def _exactly_one_amount(self) -> "AdminAdjustRequest":
        if (self.amount_paise is None) == (self.amount is None):
            raise ValueError("give exactly one of amount_paise or amount")
        return self


class WalletResponse(BaseModel):
    id: UUID
    user_id: UUID
    # Legacy: the aggregate in rupees (display only; never spendable as a whole).
    balance: float
    balance_paise: int
    real_balance_paise: int
    simulated_balance_paise: int
    currency: str
    updated_at: UTCDateTime

    @classmethod
    def from_wallet(cls, wallet) -> "WalletResponse":
        aggregate = int(wallet.real_balance_paise) + int(wallet.simulated_balance_paise)
        return cls(
            id=wallet.id,
            user_id=wallet.user_id,
            balance=_rupees(aggregate),
            balance_paise=aggregate,
            real_balance_paise=int(wallet.real_balance_paise),
            simulated_balance_paise=int(wallet.simulated_balance_paise),
            currency=wallet.currency,
            updated_at=wallet.updated_at,
        )


class TransactionResponse(BaseModel):
    id: UUID
    type: str
    source: str
    fund_type: str
    # Legacy rupee fields keep their meaning: amount moved, and the wallet
    # AGGREGATE after the transaction.
    amount: float
    amount_paise: int
    balance_after: float
    balance_after_paise: int
    fund_balance_after_paise: int
    reference_id: str | None
    note: str | None
    created_at: UTCDateTime

    @classmethod
    def from_entry(cls, txn) -> "TransactionResponse":
        return cls(
            id=txn.id,
            type=txn.type,
            source=txn.source,
            fund_type=txn.fund_type,
            amount=_rupees(int(txn.amount_paise)),
            amount_paise=int(txn.amount_paise),
            balance_after=_rupees(int(txn.balance_after_paise)),
            balance_after_paise=int(txn.balance_after_paise),
            fund_balance_after_paise=int(txn.fund_balance_after_paise),
            reference_id=txn.reference_id,
            note=txn.note,
            created_at=txn.created_at,
        )


class TransactionListResponse(BaseModel):
    items: list[TransactionResponse]
    total: int
