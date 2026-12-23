import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.audit.repository import AuditLogRepository
from app.core.exceptions import DuplicateReferenceError
from app.models.audit_log import AuditLog
from app.models.wallet import WalletTransaction
from app.wallet.funds import FUND_SIMULATED
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService


async def _actions(db_session, action):
    return (await db_session.execute(select(AuditLog).where(AuditLog.action == action))).scalars().all()


async def test_credit_writes_audit_log(db_session):
    svc = WalletService(WalletRepository(db_session), AuditLogRepository(db_session))
    user_id = uuid.uuid4()
    await svc.credit(user_id, 10000, fund=FUND_SIMULATED, source="ADMIN_ADJUSTMENT", reference_id="c1")
    logs = await _actions(db_session, "WALLET_CREDIT_ADMIN_ADJUSTMENT")
    assert len(logs) == 1 and logs[0].user_id == user_id and logs[0].resource_type == "wallet"
    assert "fund=SIMULATED" in logs[0].meta


async def test_debit_for_ride_writes_audit_log(db_session):
    svc = WalletService(WalletRepository(db_session), AuditLogRepository(db_session))
    user_id, ride_id = uuid.uuid4(), uuid.uuid4()
    await svc.credit(user_id, 10000, fund=FUND_SIMULATED, source="ADMIN_ADJUSTMENT", reference_id="c1")
    await svc.debit_for_ride(user_id, 3000, ride_id, fund=FUND_SIMULATED)
    logs = await _actions(db_session, "WALLET_DEBIT_RIDE_FARE")
    assert len(logs) == 1 and str(ride_id) in logs[0].meta


async def test_admin_adjust_writes_audit_log_with_actor(db_session):
    svc = WalletService(WalletRepository(db_session), AuditLogRepository(db_session))
    target_user, admin_user = uuid.uuid4(), uuid.uuid4()
    await svc.admin_adjust(target_user, 5000, fund=FUND_SIMULATED, reference_id="adj-1",
                           note="manual credit", actor_id=admin_user)
    logs = await _actions(db_session, "WALLET_ADMIN_ADJUST")
    assert len(logs) == 1 and logs[0].user_id == admin_user and str(target_user) in logs[0].meta


async def test_wallet_service_works_without_audit_repo(db_session):
    svc = WalletService(WalletRepository(db_session))
    wallet, _ = await svc.credit(uuid.uuid4(), 2000, fund=FUND_SIMULATED, source="ADMIN_ADJUSTMENT",
                                 reference_id="c2")
    assert wallet.balance == 20.0


async def test_legacy_amount_check_constraint_still_enforced(db_session):
    """The legacy Float CHECK (amount > 0) stays until the contract migration."""
    repo = WalletRepository(db_session)
    wallet = await repo.get_or_create(uuid.uuid4())
    db_session.add(WalletTransaction(
        wallet_id=wallet.id, type="CREDIT", source="TOPUP", fund_type="REAL", amount=-5.0,
        amount_paise=1, balance_after_paise=1, fund_balance_after_paise=1,
    ))
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_duplicate_reference_is_enforced_by_the_database(db_session):
    """Bypassing the service pre-check, the UNIQUE constraint still rejects a
    duplicate reference and the repository maps it to DuplicateReferenceError."""
    repo = WalletRepository(db_session)
    wallet = await repo.get_or_create(uuid.uuid4())
    kwargs = {"wallet_id": wallet.id, "txn_type": "CREDIT", "source": "ADMIN_ADJUSTMENT", "fund": FUND_SIMULATED,
              "amount_paise": 100, "balance_after_paise": 100, "fund_balance_after_paise": 100,
              "reference_id": "dup-ref", "note": None}
    await repo.insert_entry(**kwargs)
    with pytest.raises(DuplicateReferenceError):
        await repo.insert_entry(**kwargs)
