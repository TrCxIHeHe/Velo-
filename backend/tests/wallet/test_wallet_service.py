"""S-H05/S-H06: WalletService fund API (integer paise, isolated funds)."""
import uuid

import pytest
from sqlalchemy import select

from app.audit.repository import AuditLogRepository
from app.core.exceptions import (
    CurrencyMismatchError,
    DuplicateReferenceError,
    InsufficientBalanceError,
    InvalidTransactionAmountError,
    WalletFundMismatchError,
    WalletNotFoundError,
    WalletRealFundsDisabledError,
)
from app.models import AuditLog, Wallet, WalletTransaction
from app.wallet.funds import FUND_REAL, FUND_SIMULATED
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService


def _svc(db_session) -> WalletService:
    return WalletService(WalletRepository(db_session), AuditLogRepository(db_session))


async def _credit_sim(svc, user_id, paise, ref=None):
    return await svc.credit(user_id, paise, fund=FUND_SIMULATED, source="ADMIN_ADJUSTMENT",
                            reference_id=ref or f"t:{uuid.uuid4()}")


async def test_get_balance_creates_zero_zero_wallet(db_session):
    wallet = await _svc(db_session).get_balance(uuid.uuid4())
    assert (wallet.balance, wallet.balance_paise) == (0.0, 0)
    assert (wallet.real_balance_paise, wallet.simulated_balance_paise) == (0, 0)
    assert wallet.currency == "INR"


async def test_ensure_is_idempotent(db_session):
    repo, user_id = WalletRepository(db_session), uuid.uuid4()
    await repo.ensure(user_id)
    await repo.ensure(user_id)
    count = (await db_session.execute(select(Wallet).where(Wallet.user_id == user_id))).scalars().all()
    assert len(count) == 1


async def test_credit_moves_only_the_named_fund_and_writes_paise_ledger(db_session):
    svc, user_id = _svc(db_session), uuid.uuid4()
    wallet, txn = await _credit_sim(svc, user_id, 12345, ref="ref-1")
    assert (wallet.real_balance_paise, wallet.simulated_balance_paise) == (0, 12345)
    assert wallet.balance == 123.45 and wallet.balance_paise == 12345
    assert (txn.type, txn.fund_type, txn.amount_paise) == ("CREDIT", "SIMULATED", 12345)
    assert txn.balance_after_paise == txn.fund_balance_after_paise == 12345
    assert txn.amount is None and txn.balance_after is None  # legacy Float never written


async def test_duplicate_reference_rejected_and_balance_unchanged(db_session):
    svc, user_id = _svc(db_session), uuid.uuid4()
    await _credit_sim(svc, user_id, 5000, ref="REF-001")
    with pytest.raises(DuplicateReferenceError):
        await _credit_sim(svc, user_id, 5000, ref="REF-001")
    assert (await svc.get_balance(user_id)).simulated_balance_paise == 5000


@pytest.mark.parametrize("amount", [0, -1, 1.5, True, "100"])
async def test_invalid_amounts_rejected(db_session, amount):
    with pytest.raises(InvalidTransactionAmountError):
        await _credit_sim(_svc(db_session), uuid.uuid4(), amount)


@pytest.mark.parametrize(
    "fund, source",
    [
        (FUND_REAL, "SIMULATED_TOPUP"),      # simulated top-up can never become REAL
        (FUND_SIMULATED, "TOPUP"),           # real top-up is always REAL
        (FUND_SIMULATED, "REFUND"),          # no refunds in Stage 1
        (FUND_SIMULATED, "LEGACY_OPENING_BALANCE"),  # migration only
        (FUND_SIMULATED, "BONUS"),           # unknown source
        ("CASH", "ADMIN_ADJUSTMENT"),        # unknown fund
    ],
)
async def test_source_fund_rules(db_session, fund, source):
    with pytest.raises(WalletFundMismatchError):
        await _svc(db_session).credit(uuid.uuid4(), 100, fund=fund, source=source, reference_id="x")


async def test_real_credit_refused_and_audit_survives_rollback(db_session):
    svc, user_id = _svc(db_session), uuid.uuid4()
    with pytest.raises(WalletRealFundsDisabledError):
        await svc.credit(user_id, 1000, fund=FUND_REAL, source="ADMIN_ADJUSTMENT", reference_id="r1")
    await db_session.rollback()  # what get_db() does after the error
    denied = (await db_session.execute(
        select(AuditLog).where(AuditLog.action == "WALLET_REAL_CREDIT_DENIED"))).scalars().all()
    assert len(denied) == 1 and "amount_paise=1000" in denied[0].meta
    assert (await db_session.execute(select(WalletTransaction))).scalars().all() == []


async def test_no_cross_subsidy_simulated_cannot_pay_real(db_session):
    svc, user_id = _svc(db_session), uuid.uuid4()
    await _credit_sim(svc, user_id, 10000)
    with pytest.raises(InsufficientBalanceError):
        await svc.debit_for_ride(user_id, 5000, uuid.uuid4(), fund=FUND_REAL)
    assert (await svc.get_balance(user_id)).simulated_balance_paise == 10000


async def test_no_cross_subsidy_real_cannot_pay_simulated(db_session, razorpay_enabled):
    svc, user_id = _svc(db_session), uuid.uuid4()
    await svc.credit(user_id, 10000, fund=FUND_REAL, source="TOPUP", reference_id="razorpay:p1")
    with pytest.raises(InsufficientBalanceError):
        await svc.debit_for_ride(user_id, 5000, uuid.uuid4(), fund=FUND_SIMULATED)
    wallet = await svc.get_balance(user_id)
    assert (wallet.real_balance_paise, wallet.simulated_balance_paise) == (10000, 0)


async def test_debit_for_ride_debits_named_fund(db_session):
    svc, user_id, ride_id = _svc(db_session), uuid.uuid4(), uuid.uuid4()
    await _credit_sim(svc, user_id, 20000)
    wallet = await svc.debit_for_ride(user_id, 5050, ride_id, fund=FUND_SIMULATED, currency="INR")
    assert wallet.simulated_balance_paise == 14950
    txn = (await db_session.execute(
        select(WalletTransaction).where(WalletTransaction.reference_id == f"ride:{ride_id}"))).scalar_one()
    assert (txn.source, txn.type, txn.fund_type, txn.amount_paise) == ("RIDE_FARE", "DEBIT", "SIMULATED", 5050)
    assert txn.balance_after_paise == 14950


async def test_insufficient_debit_leaves_balance(db_session):
    svc, user_id = _svc(db_session), uuid.uuid4()
    await _credit_sim(svc, user_id, 1000)
    with pytest.raises(InsufficientBalanceError):
        await svc.debit_for_ride(user_id, 10000, uuid.uuid4(), fund=FUND_SIMULATED)
    assert (await svc.get_balance(user_id)).simulated_balance_paise == 1000


async def test_debit_without_wallet_and_currency_mismatch(db_session):
    svc, user_id = _svc(db_session), uuid.uuid4()
    with pytest.raises(WalletNotFoundError):
        await svc.debit_for_ride(user_id, 100, uuid.uuid4(), fund=FUND_SIMULATED)
    await _credit_sim(svc, user_id, 1000)
    with pytest.raises(CurrencyMismatchError):
        await svc.debit_for_ride(user_id, 100, uuid.uuid4(), fund=FUND_SIMULATED, currency="USD")


async def test_admin_adjust_credit_debit_and_zero(db_session):
    svc, user_id, admin = _svc(db_session), uuid.uuid4(), uuid.uuid4()
    w = await svc.admin_adjust(user_id, 5000, fund=FUND_SIMULATED, reference_id="a1", note="n", actor_id=admin)
    assert w.simulated_balance_paise == 5000
    w = await svc.admin_adjust(user_id, -2000, fund=FUND_SIMULATED, reference_id="a2", note=None, actor_id=admin)
    assert w.simulated_balance_paise == 3000
    with pytest.raises(InsufficientBalanceError):
        await svc.admin_adjust(user_id, -9999, fund=FUND_SIMULATED, reference_id="a3", note=None)
    with pytest.raises(InvalidTransactionAmountError):
        await svc.admin_adjust(user_id, 0, fund=FUND_SIMULATED, reference_id="a4", note=None)


async def test_admin_real_credit_refused(db_session):
    with pytest.raises(WalletRealFundsDisabledError):
        await _svc(db_session).admin_adjust(uuid.uuid4(), 100, fund=FUND_REAL, reference_id="a", note=None)


async def test_check_sufficient_is_fund_specific(db_session):
    svc, user_id = _svc(db_session), uuid.uuid4()
    await _credit_sim(svc, user_id, 5000)  # min ride balance is ₹20
    assert await svc.check_sufficient_for_ride(user_id, FUND_SIMULATED) is True
    assert await svc.check_sufficient_for_ride(user_id, FUND_REAL) is False
