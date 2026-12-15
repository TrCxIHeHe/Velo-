import uuid
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payment_order import PaymentOrder

DAILY_WINDOW = timedelta(hours=24)


class PaymentOrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self, *, user_id: uuid.UUID, provider: str, amount_paise: int, currency: str, expires_at: datetime
    ) -> PaymentOrder:
        order = PaymentOrder(
            user_id=user_id, provider=provider, amount_paise=amount_paise, currency=currency,
            status="PENDING", expires_at=expires_at,
        )
        self.session.add(order)
        await self.session.flush()
        return order

    async def find(self, order_id: uuid.UUID) -> PaymentOrder | None:
        result = await self.session.execute(
            select(PaymentOrder).where(PaymentOrder.id == order_id).execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def find_for_update(self, order_id: uuid.UUID) -> PaymentOrder | None:
        result = await self.session.execute(
            select(PaymentOrder)
            .where(PaymentOrder.id == order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def daily_committed_paise(self, user_id: uuid.UUID, provider: str, now: datetime) -> int:
        """Amount counted against the rolling 24 h cap: orders CREDITED in the
        window plus still-live PENDING orders created in the window. Expired
        PENDING orders never count. Call under the wallet row lock so the
        check-then-insert is serialised per user."""
        window_start = now - DAILY_WINDOW
        query = select(func.coalesce(func.sum(PaymentOrder.amount_paise), 0)).where(
            PaymentOrder.user_id == user_id,
            PaymentOrder.provider == provider,
            or_(
                and_(PaymentOrder.status == "CREDITED", PaymentOrder.credited_at >= window_start),
                and_(
                    PaymentOrder.status == "PENDING",
                    PaymentOrder.expires_at > now,
                    PaymentOrder.created_at >= window_start,
                ),
            ),
        )
        return int((await self.session.execute(query)).scalar_one())
