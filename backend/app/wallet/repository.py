import uuid
from datetime import datetime, timezone

from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DuplicateReferenceError
from app.models.wallet import FUND_REAL, FUND_SIMULATED, Wallet, WalletTransaction

_REFERENCE_UNIQUE_MARKERS = ("uq_wallet_txn_reference", "wallet_transactions.reference_id")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fund_column(fund: str):
    if fund == FUND_REAL:
        return Wallet.real_balance_paise
    if fund == FUND_SIMULATED:
        return Wallet.simulated_balance_paise
    raise ValueError(f"unknown fund {fund!r}")


class WalletRepository:
    """Wallet persistence. Money is integer paise only; the legacy Float
    columns are never written (expand/contract, see migration 20261212_0002)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_by_user_id(self, user_id: uuid.UUID) -> Wallet | None:
        result = await self.session.execute(
            select(Wallet).where(Wallet.user_id == user_id).execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def find_by_user_id_for_update(self, user_id: uuid.UUID) -> Wallet | None:
        result = await self.session.execute(
            select(Wallet)
            .where(Wallet.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def ensure(self, user_id: uuid.UUID, currency: str = "INR") -> None:
        """Create the user's wallet (zero/zero) if it does not exist.

        ``INSERT ... ON CONFLICT (user_id) DO NOTHING`` so concurrent
        first-time requests never raise IntegrityError and never create two
        wallets.
        """
        dialect = self.session.get_bind().dialect.name
        insert = pg_insert if dialect == "postgresql" else sqlite_insert
        now = _utcnow()
        stmt = (
            insert(Wallet)
            .values(
                id=uuid.uuid4(), user_id=user_id, currency=currency,
                real_balance_paise=0, simulated_balance_paise=0,
                created_at=now, updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["user_id"])
        )
        await self.session.execute(stmt)

    async def get_or_create(self, user_id: uuid.UUID, currency: str = "INR") -> Wallet:
        await self.ensure(user_id, currency)
        wallet = await self.find_by_user_id(user_id)
        assert wallet is not None
        return wallet

    async def get_or_create_for_update(self, user_id: uuid.UUID, currency: str = "INR") -> Wallet:
        await self.ensure(user_id, currency)
        wallet = await self.find_by_user_id_for_update(user_id)
        assert wallet is not None
        return wallet

    async def apply_delta(self, wallet_id: uuid.UUID, fund: str, delta_paise: int) -> tuple[int, int] | None:
        """Atomically add ``delta_paise`` to one fund, never below zero.

        Single conditional UPDATE ... RETURNING. Returns the new
        (real_balance_paise, simulated_balance_paise), or None when the fund
        would go negative (caller raises InsufficientBalanceError).
        """
        column = _fund_column(fund)
        stmt = (
            update(Wallet)
            .where(Wallet.id == wallet_id, column + delta_paise >= 0)
            .values({column: column + delta_paise, Wallet.updated_at: _utcnow()})
            .returning(Wallet.real_balance_paise, Wallet.simulated_balance_paise)
            .execution_options(synchronize_session=False)
        )
        row = (await self.session.execute(stmt)).first()
        if row is None:
            return None
        # Keep any loaded Wallet instance consistent with the database.
        wallet = await self.session.get(Wallet, wallet_id, populate_existing=True)
        assert wallet is not None
        return int(row[0]), int(row[1])

    async def insert_entry(
        self,
        *,
        wallet_id: uuid.UUID,
        txn_type: str,
        source: str,
        fund: str,
        amount_paise: int,
        balance_after_paise: int,
        fund_balance_after_paise: int,
        reference_id: str | None,
        note: str | None,
    ) -> WalletTransaction:
        txn = WalletTransaction(
            wallet_id=wallet_id,
            type=txn_type,
            source=source,
            fund_type=fund,
            amount_paise=amount_paise,
            balance_after_paise=balance_after_paise,
            fund_balance_after_paise=fund_balance_after_paise,
            reference_id=reference_id,
            note=note,
        )
        self.session.add(txn)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            if any(marker in str(exc.orig) for marker in _REFERENCE_UNIQUE_MARKERS):
                raise DuplicateReferenceError() from exc
            raise
        return txn

    async def find_transaction_by_reference(self, reference_id: str) -> WalletTransaction | None:
        result = await self.session.execute(
            select(WalletTransaction).where(WalletTransaction.reference_id == reference_id)
        )
        return result.scalar_one_or_none()

    async def list_transactions(
        self, wallet_id: uuid.UUID, skip: int = 0, limit: int = 20
    ) -> tuple[list[WalletTransaction], int]:
        count_result = await self.session.execute(
            select(func.count()).where(WalletTransaction.wallet_id == wallet_id)
        )
        total = count_result.scalar_one()
        result = await self.session.execute(
            select(WalletTransaction)
            .where(WalletTransaction.wallet_id == wallet_id)
            .order_by(WalletTransaction.created_at.desc(), WalletTransaction.id.desc())
            .offset(skip)
            .limit(limit)
        )
        return list(result.scalars()), total

    async def count_wallets(self) -> int:
        result = await self.session.execute(select(func.count()).select_from(Wallet))
        return result.scalar_one()

    async def sum_paise(self, *, source: str, fund: str, txn_type: str | None = None) -> int:
        """Sum of ``amount_paise`` for one source within ONE fund (admin
        revenue). Signed: DEBIT rows count negative when ``txn_type`` is None."""
        signed = case((WalletTransaction.type == "DEBIT", -WalletTransaction.amount_paise),
                      else_=WalletTransaction.amount_paise)
        amount = WalletTransaction.amount_paise if txn_type else signed
        query = select(func.coalesce(func.sum(amount), 0)).where(
            WalletTransaction.source == source, WalletTransaction.fund_type == fund
        )
        if txn_type:
            query = query.where(WalletTransaction.type == txn_type)
        return int((await self.session.execute(query)).scalar_one())
