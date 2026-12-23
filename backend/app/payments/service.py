"""Razorpay top-ups: RETAINED FOR STAGE 3, DISABLED IN THIS RELEASE.

The routes answer 503 PAYMENTS_PROVIDER_DISABLED unless PAYMENTS_PROVIDER is
"razorpay", which the config validator refuses until real_payments_ready().
Even when reached, crediting REAL funds goes through WalletService.credit(),
which refuses REAL credit until real_payments_ready(). Order reconciliation
(PAY-H01) is deferred: see docs/release/stage1-deferred.md.
"""
import json
import logging
import uuid

from app.core.exceptions import DuplicateReferenceError, InvalidWebhookSignatureError
from app.payments.gateway import RazorpayGateway
from app.payments.schemas import CreateOrderResponse
from app.wallet.funds import FUND_REAL, SOURCE_TOPUP
from app.wallet.service import WalletService

logger = logging.getLogger(__name__)

# Only this event moves money into the wallet. Razorpay also sends order.paid
# for the same transaction; payment.captured is the single source of truth.
CREDITABLE_EVENT = "payment.captured"


class PaymentService:
    def __init__(self, gateway: RazorpayGateway, wallet_service: WalletService) -> None:
        self.gateway = gateway
        self.wallet_service = wallet_service

    async def create_order(self, user_id: uuid.UUID, amount_paise: int) -> CreateOrderResponse:
        order = self.gateway.create_order(
            amount_paise, receipt=f"topup:{user_id}:{uuid.uuid4().hex[:12]}", notes={"user_id": str(user_id)}
        )
        return CreateOrderResponse(
            order_id=order["id"],
            amount_paise=int(order.get("amount", amount_paise)),
            currency=order.get("currency", "INR"),
            key_id=self.gateway.key_id,
        )

    async def handle_webhook(self, raw_body: bytes, signature: str) -> None:
        if not self.gateway.verify_webhook_signature(raw_body, signature):
            raise InvalidWebhookSignatureError()

        event = json.loads(raw_body)
        event_type = event.get("event")
        if event_type != CREDITABLE_EVENT:
            logger.info("Ignoring Razorpay webhook event=%s (not creditable)", event_type)
            return

        payment = event["payload"]["payment"]["entity"]
        user_id_raw = (payment.get("notes") or {}).get("user_id")
        if not user_id_raw:
            logger.warning("Razorpay payment.captured with no user_id in notes: payment_id=%s", payment.get("id"))
            return

        amount_paise = int(payment["amount"])  # Razorpay amounts are integer paise
        payment_id = payment["id"]
        try:
            await self.wallet_service.credit(
                uuid.UUID(user_id_raw), amount_paise, fund=FUND_REAL, source=SOURCE_TOPUP,
                reference_id=f"razorpay:{payment_id}", note="Razorpay payment.captured",
            )
        except DuplicateReferenceError:
            # Razorpay retries on any non-2xx: the payment was already credited.
            logger.info("Razorpay webhook retry for already-credited payment_id=%s", payment_id)
