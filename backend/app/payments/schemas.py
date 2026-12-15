from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, StrictInt

from app.core.timeutil import UTCDateTime
from app.wallet.schemas import WalletResponse


# ── Razorpay (retained for Stage 3; disabled in this release) ───────────────
class CreateOrderRequest(BaseModel):
    amount_paise: StrictInt = Field(..., gt=0, description="Amount in paise (integer).")


class CreateOrderResponse(BaseModel):
    order_id: str
    amount_paise: int
    currency: str
    key_id: str  # Razorpay key_id: public, needed by the client SDK to open checkout


# ── Simulated payments (Stage 1) ─────────────────────────────────────────────
class SimulatedOrderRequest(BaseModel):
    # Strict: 100.0 or "100" are rejected, never coerced.
    amount_paise: StrictInt


class PaymentOrderResponse(BaseModel):
    order_id: UUID
    amount_paise: int
    currency: str
    provider: str
    status: str
    expires_at: UTCDateTime
    credited_at: UTCDateTime | None = None

    @classmethod
    def from_order(cls, order) -> "PaymentOrderResponse":
        return cls(
            order_id=order.id,
            amount_paise=int(order.amount_paise),
            currency=order.currency,
            provider=order.provider,
            status=order.status,
            expires_at=order.expires_at,
            credited_at=order.credited_at,
        )


class SimulatedConfirmResponse(BaseModel):
    order: PaymentOrderResponse
    wallet: WalletResponse
    # Always true: this credit is demo money, never real.
    simulated: Literal[True] = True
