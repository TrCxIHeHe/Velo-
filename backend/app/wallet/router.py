"""Wallet routes.

Errors are NOT caught here: an ``AppException`` propagates, ``get_db()``
rolls the transaction back, and the global handler in ``main.py`` returns the
standard envelope. (Catching it here used to let ``get_db()`` COMMIT writes
made before the failure.)
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.repository import AuditLogRepository
from app.auth.dependencies import CurrentUser, require_role
from app.core.exceptions import WalletTopUpDisabledError
from app.core.money import to_paise
from app.core.rate_limit import limiter
from app.core.response import success_response
from app.database import get_db
from app.wallet.repository import WalletRepository
from app.wallet.schemas import AdminAdjustRequest
from app.wallet.service import WalletService

router = APIRouter(prefix="/wallet", tags=["wallet"])


def get_wallet_service(session: Annotated[AsyncSession, Depends(get_db)]) -> WalletService:
    return WalletService(WalletRepository(session), AuditLogRepository(session))


WalletServiceDep = Annotated[WalletService, Depends(get_wallet_service)]


@router.get("")
async def get_balance(current_user: CurrentUser, service: WalletServiceDep):
    wallet = await service.get_balance(current_user.id)
    return success_response(wallet.model_dump(mode="json"))


@router.post("/topup")
@limiter.limit("10/minute")
async def top_up(request: Request, current_user: CurrentUser):
    """BREAKING (intentional, Stage 1): direct top-up credited any amount the
    client asked for. Disabled for security; use the simulated payment
    orders (/api/v1/payments/simulated/orders). The body is ignored."""
    raise WalletTopUpDisabledError()


@router.get("/transactions")
async def list_transactions(
    current_user: CurrentUser,
    service: WalletServiceDep,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    result = await service.list_transactions(current_user.id, skip, limit)
    return success_response(result.model_dump(mode="json"))


@router.post("/admin/adjust", dependencies=[Depends(require_role("ADMIN"))])
async def admin_adjust(body: AdminAdjustRequest, admin_user: CurrentUser, service: WalletServiceDep):
    amount_paise = body.amount_paise if body.amount_paise is not None else to_paise(body.amount)
    wallet = await service.admin_adjust(
        body.user_id, amount_paise, fund=body.fund_type, reference_id=body.reference_id,
        note=body.note, actor_id=admin_user.id,
    )
    return success_response(wallet.model_dump(mode="json"))
