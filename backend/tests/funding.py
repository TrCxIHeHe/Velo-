"""Test-only wallet funding (replaces the removed WalletService.top_up()).

Credits the SIMULATED fund through the real WalletService.credit() path as an
ADMIN_ADJUSTMENT, so tests exercise the same ledger/fund rules as production.
"""
import uuid
from decimal import Decimal

from app.audit.repository import AuditLogRepository
from app.core.money import to_paise
from app.wallet.funds import FUND_SIMULATED, SOURCE_ADMIN_ADJUSTMENT
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService


async def fund_simulated(session, user_id: uuid.UUID, rupees: float | str | Decimal) -> None:
    await WalletService(WalletRepository(session), AuditLogRepository(session)).credit(
        user_id, to_paise(Decimal(str(rupees))), fund=FUND_SIMULATED, source=SOURCE_ADMIN_ADJUSTMENT,
        reference_id=f"test-fund:{uuid.uuid4()}", note="test funding",
    )


async def fund_real(session, user_id: uuid.UUID, rupees: float | str | Decimal) -> None:
    """TEST-ONLY REAL funding for hardware-path tests.

    Production refuses every REAL credit until real payments are enabled, so
    this writes through the repository directly (same ledger shape, same
    atomic update) to let tests exercise HARDWARE rides, which may only be
    paid from REAL money.
    """
    from app.wallet.funds import FUND_REAL

    repo = WalletRepository(session)
    wallet = await repo.get_or_create_for_update(user_id)
    paise = to_paise(Decimal(str(rupees)))
    real, simulated = await repo.apply_delta(wallet.id, FUND_REAL, paise)
    await repo.insert_entry(
        wallet_id=wallet.id, txn_type="CREDIT", source="TOPUP", fund=FUND_REAL, amount_paise=paise,
        balance_after_paise=real + simulated, fund_balance_after_paise=real,
        reference_id=f"test-real:{uuid.uuid4()}", note="test-only REAL funding",
    )
