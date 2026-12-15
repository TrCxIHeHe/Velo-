"""S-H05/S-H06 on real PostgreSQL: row locks and atomic conditional updates."""
import asyncio
import uuid

from sqlalchemy import func, select

from app.audit.repository import AuditLogRepository
from app.config import settings
from app.core.exceptions import (
    AppException,
    DuplicateReferenceError,
    InsufficientBalanceError,
)
from app.models import PaymentOrder, Wallet, WalletTransaction
from app.payments.repository import PaymentOrderRepository
from app.payments.simulated_service import SimulatedPaymentService
from app.wallet.funds import FUND_SIMULATED
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService
from tests.pg.pg_support import requires_pg

pytestmark = requires_pg


def _wallets(s):
    return WalletService(WalletRepository(s), AuditLogRepository(s))


def _payments(s):
    return SimulatedPaymentService(PaymentOrderRepository(s), _wallets(s))


async def _in_session(factory, fn):
    """Run fn(session) in its own transaction; commit on success, roll back
    and return the exception otherwise (what get_db() does per request)."""
    async with factory() as s:
        try:
            result = await fn(s)
            await s.commit()
            return result
        except AppException as exc:
            await s.rollback()
            return exc


async def _count(factory, model, *where):
    async with factory() as s:
        return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def test_concurrent_confirms_credit_exactly_once(pg_factory, pg_user):
    user = await pg_user()
    order = await _in_session(pg_factory, lambda s: _payments(s).create_order(user, 10000))
    results = await asyncio.gather(*[
        _in_session(pg_factory, lambda s: _payments(s).confirm_order(user, order.order_id)) for _ in range(5)
    ])
    assert all(not isinstance(r, Exception) for r in results)
    assert await _count(pg_factory, WalletTransaction) == 1
    async with pg_factory() as s:
        wallet = (await s.execute(select(Wallet).where(Wallet.user_id == user.id))).scalar_one()
    assert (wallet.real_balance_paise, wallet.simulated_balance_paise) == (0, 10000)


async def test_first_time_concurrent_creates_one_wallet_and_honour_cap(pg_factory, pg_user, monkeypatch):
    """No wallet row yet: simultaneous first requests never 500 (upsert) and
    the wallet lock serialises the cap check."""
    monkeypatch.setattr(settings, "SIMULATED_PAYMENT_DAILY_CAP_PAISE", 30000)
    user = await pg_user()
    results = await asyncio.gather(*[
        _in_session(pg_factory, lambda s: _payments(s).create_order(user, 10000)) for _ in range(6)
    ])
    created = [r for r in results if not isinstance(r, Exception)]
    refused = [r for r in results if isinstance(r, Exception)]
    assert len(created) == 3
    assert {type(r).__name__ for r in refused} == {"PaymentDailyLimitExceededError"}
    assert await _count(pg_factory, Wallet, Wallet.user_id == user.id) == 1
    assert await _count(pg_factory, PaymentOrder) == 3


async def test_concurrent_debits_never_overdraw(pg_factory, pg_user):
    user = await pg_user()
    await _in_session(pg_factory, lambda s: _wallets(s).credit(
        user.id, 10000, fund=FUND_SIMULATED, source="ADMIN_ADJUSTMENT", reference_id="seed"))
    results = await asyncio.gather(*[
        _in_session(pg_factory, lambda s: _wallets(s).debit_for_ride(
            user.id, 6000, uuid.uuid4(), fund=FUND_SIMULATED)) for _ in range(4)
    ])
    assert sum(1 for r in results if not isinstance(r, Exception)) == 1
    assert all(isinstance(r, InsufficientBalanceError) for r in results if isinstance(r, Exception))
    async with pg_factory() as s:
        wallet = (await s.execute(select(Wallet).where(Wallet.user_id == user.id))).scalar_one()
    assert wallet.simulated_balance_paise == 4000


async def test_duplicate_reference_race_credits_once(pg_factory, pg_user):
    """The UNIQUE reference is the backstop when two credits race past the
    pre-check: the loser's balance change is rolled back with its ledger row."""
    user = await pg_user()

    async def credit(s):
        return await _wallets(s).credit(
            user.id, 5000, fund=FUND_SIMULATED, source="ADMIN_ADJUSTMENT", reference_id="same-ref")

    results = await asyncio.gather(*[_in_session(pg_factory, credit) for _ in range(4)])
    assert sum(1 for r in results if not isinstance(r, Exception)) == 1
    losers = [r for r in results if isinstance(r, Exception)]
    assert len(losers) == 3 and all(isinstance(r, DuplicateReferenceError) for r in losers)
    assert await _count(pg_factory, WalletTransaction) == 1
    async with pg_factory() as s:
        wallet = (await s.execute(select(Wallet).where(Wallet.user_id == user.id))).scalar_one()
    assert wallet.simulated_balance_paise == 5000


async def test_ledger_failure_rolls_back_balance(pg_factory, pg_user):
    user = await pg_user()
    await _in_session(pg_factory, lambda s: _wallets(s).credit(
        user.id, 1000, fund=FUND_SIMULATED, source="ADMIN_ADJUSTMENT", reference_id="r1"))

    async def failing(s):
        repo = WalletRepository(s)
        wallet = await repo.find_by_user_id_for_update(user.id)
        await repo.apply_delta(wallet.id, FUND_SIMULATED, 500)
        await repo.insert_entry(  # duplicate reference -> fails after the balance change
            wallet_id=wallet.id, txn_type="CREDIT", source="ADMIN_ADJUSTMENT", fund=FUND_SIMULATED,
            amount_paise=500, balance_after_paise=1500, fund_balance_after_paise=1500,
            reference_id="r1", note=None)

    result = await _in_session(pg_factory, failing)
    assert isinstance(result, DuplicateReferenceError)
    async with pg_factory() as s:
        wallet = (await s.execute(select(Wallet).where(Wallet.user_id == user.id))).scalar_one()
    assert wallet.simulated_balance_paise == 1000


async def test_get_or_create_race(pg_factory, pg_user):
    user = await pg_user()
    await asyncio.gather(*[
        _in_session(pg_factory, lambda s: _wallets(s).get_balance(user.id)) for _ in range(8)
    ])
    assert await _count(pg_factory, Wallet, Wallet.user_id == user.id) == 1
