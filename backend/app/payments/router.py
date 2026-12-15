"""Payment routes.

* /payments/simulated/*   Stage 1 demo top-ups (simulated money).
* /payments/orders, /payments/webhook   Razorpay, retained for Stage 3:
  503 PAYMENTS_PROVIDER_DISABLED unless PAYMENTS_PROVIDER=razorpay (which the
  config validator refuses in this release).

Errors propagate to the global handler so get_db() rolls back.
"""
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.repository import AuditLogRepository
from app.auth.dependencies import CurrentUser
from app.config import settings
from app.core.exceptions import PaymentsProviderDisabledError
from app.core.rate_limit import limiter
from app.core.response import success_response
from app.database import get_db
from app.payments.gateway import RazorpayGateway, get_razorpay_gateway
from app.payments.repository import PaymentOrderRepository
from app.payments.schemas import CreateOrderRequest, SimulatedOrderRequest
from app.payments.service import PaymentService
from app.payments.simulated_service import SimulatedPaymentService
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService

router = APIRouter(prefix="/payments", tags=["payments"])


def _wallet_service(session: AsyncSession) -> WalletService:
    return WalletService(WalletRepository(session), AuditLogRepository(session))


def get_payment_service(
    session: Annotated[AsyncSession, Depends(get_db)],
    gateway: Annotated[RazorpayGateway, Depends(get_razorpay_gateway)],
) -> PaymentService:
    return PaymentService(gateway, _wallet_service(session))


def get_simulated_payment_service(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> SimulatedPaymentService:
    return SimulatedPaymentService(PaymentOrderRepository(session), _wallet_service(session))


PaymentServiceDep = Annotated[PaymentService, Depends(get_payment_service)]
SimulatedServiceDep = Annotated[SimulatedPaymentService, Depends(get_simulated_payment_service)]


def _require_razorpay() -> None:
    if settings.PAYMENTS_PROVIDER != "razorpay":
        raise PaymentsProviderDisabledError()


# ── Simulated payments (Stage 1) ─────────────────────────────────────────────
@router.post("/simulated/orders")
@limiter.limit("20/minute")
async def create_simulated_order(
    request: Request, body: SimulatedOrderRequest, current_user: CurrentUser, service: SimulatedServiceDep
):
    """Create a PENDING simulated top-up order (demo credit, not real money)."""
    order = await service.create_order(current_user, body.amount_paise)
    return success_response(order.model_dump(), status_code=201)


@router.post("/simulated/orders/{order_id}/confirm")
@limiter.limit("20/minute")
async def confirm_simulated_order(
    request: Request, order_id: uuid.UUID, current_user: CurrentUser, service: SimulatedServiceDep
):
    """Credit the order's amount to the SIMULATED fund, exactly once.
    Repeating the call returns the same result without a new ledger row."""
    result = await service.confirm_order(current_user, order_id)
    return success_response(result.model_dump())


@router.get("/simulated/orders/{order_id}")
async def get_simulated_order(order_id: uuid.UUID, current_user: CurrentUser, service: SimulatedServiceDep):
    order = await service.get_order(current_user, order_id)
    return success_response(order.model_dump())


# ── Razorpay (disabled in this release) ──────────────────────────────────────
@router.post("/orders")
@limiter.limit("10/minute")
async def create_order(
    request: Request, body: CreateOrderRequest, current_user: CurrentUser, service: PaymentServiceDep
):
    """Razorpay order for a REAL top-up. The wallet is credited only by a
    verified webhook, never by this endpoint."""
    _require_razorpay()
    order = await service.create_order(current_user.id, body.amount_paise)
    return success_response(order.model_dump(), status_code=201)


@router.post("/webhook")
async def razorpay_webhook(
    request: Request, service: PaymentServiceDep, x_razorpay_signature: Annotated[str, Header()] = ""
):
    """Called by Razorpay; authenticity comes from the HMAC signature over the
    raw body. Refused (before reading the body) while the provider is off."""
    _require_razorpay()
    raw_body = await request.body()
    await service.handle_webhook(raw_body, x_razorpay_signature)
    return success_response({"status": "ok"})
