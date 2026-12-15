"""Simulated wallet top-ups (Stage 1). Demo credit only, never real money.

Lifecycle: create (PENDING, expires after SIMULATED_ORDER_TTL_MINUTES) ->
confirm -> CREDITED exactly once. Enforced: provider enabled, demo policy
(production allowlist), ownership, expiry, per-order maximum, rolling 24 h
cap, idempotent confirm.

Lock order (global protocol): payment_order -> wallet.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.core.demo_policy import simulation_allowed
from app.core.exceptions import (
    PaymentAmountInvalidError,
    PaymentDailyLimitExceededError,
    PaymentOrderExpiredError,
    PaymentOrderInvalidStateError,
    PaymentOrderNotFoundError,
    PaymentsSimulationDisabledError,
    PaymentsSimulationForbiddenError,
)
from app.models.payment_order import PaymentOrder
from app.payments.repository import PaymentOrderRepository
from app.payments.schemas import PaymentOrderResponse, SimulatedConfirmResponse
from app.wallet.funds import FUND_SIMULATED, SOURCE_SIMULATED_TOPUP
from app.wallet.service import WalletService

PROVIDER = "SIMULATED"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class SimulatedPaymentService:
    def __init__(self, order_repo: PaymentOrderRepository, wallet_service: WalletService) -> None:
        self.order_repo = order_repo
        self.wallet_service = wallet_service

    def _require_enabled(self, user) -> None:
        if settings.PAYMENTS_PROVIDER != "simulated":
            raise PaymentsSimulationDisabledError()
        if not simulation_allowed(user):
            raise PaymentsSimulationForbiddenError()

    async def _owned(self, user, order_id: uuid.UUID, *, lock: bool) -> PaymentOrder:
        order = await (self.order_repo.find_for_update(order_id) if lock else self.order_repo.find(order_id))
        # Someone else's order is indistinguishable from a missing one.
        if order is None or order.user_id != user.id or order.provider != PROVIDER:
            raise PaymentOrderNotFoundError()
        return order

    async def create_order(self, user, amount_paise: int) -> PaymentOrderResponse:
        self._require_enabled(user)
        if not 0 < amount_paise <= settings.SIMULATED_PAYMENT_MAX_ORDER_PAISE:
            raise PaymentAmountInvalidError(
                f"amount_paise must be between 1 and {settings.SIMULATED_PAYMENT_MAX_ORDER_PAISE}."
            )
        # Ensure + lock the wallet row: serialises the cap check per user, and
        # concurrent first-time requests never collide on wallet creation.
        await self.wallet_service.wallet_repo.get_or_create_for_update(
            user.id, settings.WALLET_DEFAULT_CURRENCY
        )
        now = _utcnow()
        used = await self.order_repo.daily_committed_paise(user.id, PROVIDER, now)
        if used + amount_paise > settings.SIMULATED_PAYMENT_DAILY_CAP_PAISE:
            raise PaymentDailyLimitExceededError()
        order = await self.order_repo.create(
            user_id=user.id, provider=PROVIDER, amount_paise=amount_paise,
            currency=settings.WALLET_DEFAULT_CURRENCY,
            expires_at=now + timedelta(minutes=settings.SIMULATED_ORDER_TTL_MINUTES),
        )
        return PaymentOrderResponse.from_order(order)

    async def get_order(self, user, order_id: uuid.UUID) -> PaymentOrderResponse:
        return PaymentOrderResponse.from_order(await self._owned(user, order_id, lock=False))

    async def confirm_order(self, user, order_id: uuid.UUID) -> SimulatedConfirmResponse:
        self._require_enabled(user)
        order = await self._owned(user, order_id, lock=True)
        now = _utcnow()

        if order.status == "CREDITED":
            # Idempotent repeat: same result, no new ledger row.
            wallet = await self.wallet_service.get_balance(user.id)
            return SimulatedConfirmResponse(order=PaymentOrderResponse.from_order(order), wallet=wallet)
        if order.status == "PENDING" and order.expires_at <= now:
            order.status = "EXPIRED"
            order.updated_at = now
            # Explicit commit: the request fails with 409 and get_db() rolls
            # back, but the order's EXPIRED state must persist.
            await self.order_repo.session.commit()
            raise PaymentOrderExpiredError()
        if order.status == "EXPIRED":
            raise PaymentOrderExpiredError()
        if order.status != "PENDING":
            raise PaymentOrderInvalidStateError()

        wallet, txn = await self.wallet_service.credit(
            user.id, order.amount_paise, fund=FUND_SIMULATED, source=SOURCE_SIMULATED_TOPUP,
            reference_id=f"simulated-order:{order.id}",
            note="Simulated top-up: demo credit, not real money",
        )
        order.status = "CREDITED"
        order.credited_at = now
        order.updated_at = now
        order.wallet_transaction_id = txn.id
        await self.order_repo.session.flush()
        return SimulatedConfirmResponse(order=PaymentOrderResponse.from_order(order), wallet=wallet)
