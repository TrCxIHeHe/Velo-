"""Wallet service: every money movement names its fund explicitly.

* Integer paise only. A fund can never go negative: the balance change is one
  conditional UPDATE (``WalletRepository.apply_delta``) under the wallet row
  lock, and the ledger row is written in the same transaction.
* No fallback between REAL and SIMULATED, and no default fund.
* Source -> fund rules live in ``app.wallet.funds``.
* Any REAL credit is refused until ``real_payments_ready()`` (never in
  Stage 1); the denied attempt is audit-logged and that audit row is committed
  before raising, so it survives the request's rollback.
"""
from __future__ import annotations

import uuid

from app.audit.repository import AuditLogRepository
from app.config import settings
from app.core.capabilities import real_payments_ready
from app.core.exceptions import (
    CurrencyMismatchError,
    DuplicateReferenceError,
    InsufficientBalanceError,
    InvalidTransactionAmountError,
    WalletFundMismatchError,
    WalletNotFoundError,
    WalletRealFundsDisabledError,
)
from app.core.money import to_paise
from app.models.wallet import Wallet, WalletTransaction
from app.wallet.funds import (
    CALLER_CHOSEN_FUND_SOURCES,
    FIXED_FUND_BY_SOURCE,
    FORBIDDEN_SOURCES,
    FUND_REAL,
    FUND_SIMULATED,
    FUND_TYPES,
    SOURCE_ADMIN_ADJUSTMENT,
    SOURCE_RIDE_FARE,
)
from app.wallet.repository import WalletRepository
from app.wallet.schemas import (
    TransactionListResponse,
    TransactionResponse,
    WalletResponse,
)


def fund_balance(wallet: Wallet, fund: str) -> int:
    if fund == FUND_REAL:
        return int(wallet.real_balance_paise)
    if fund == FUND_SIMULATED:
        return int(wallet.simulated_balance_paise)
    raise WalletFundMismatchError(f"Unknown fund {fund!r}.")


class WalletService:
    def __init__(self, wallet_repo: WalletRepository, audit_repo: AuditLogRepository | None = None) -> None:
        self.wallet_repo = wallet_repo
        self.audit_repo = audit_repo

    async def _audit(self, actor_id: uuid.UUID | None, action: str, resource_id: str, meta: str) -> None:
        if self.audit_repo is not None:
            await self.audit_repo.log(actor_id, action, "wallet", resource_id, meta)

    # ── Reads ────────────────────────────────────────────────────────────────
    async def get_wallet(self, user_id: uuid.UUID) -> Wallet:
        return await self.wallet_repo.get_or_create(user_id, settings.WALLET_DEFAULT_CURRENCY)

    async def get_balance(self, user_id: uuid.UUID) -> WalletResponse:
        return WalletResponse.from_wallet(await self.get_wallet(user_id))

    async def list_transactions(
        self, user_id: uuid.UUID, skip: int = 0, limit: int = 20
    ) -> TransactionListResponse:
        wallet = await self.get_wallet(user_id)
        txns, total = await self.wallet_repo.list_transactions(wallet.id, skip, limit)
        return TransactionListResponse(items=[TransactionResponse.from_entry(t) for t in txns], total=total)

    async def check_sufficient_for_ride(self, user_id: uuid.UUID, fund: str) -> bool:
        """Minimum balance to start a ride, checked against ONE fund only."""
        wallet = await self.wallet_repo.find_by_user_id(user_id)
        if wallet is None:
            return False
        return fund_balance(wallet, fund) >= to_paise(settings.WALLET_MIN_RIDE_BALANCE)

    # ── Writes ───────────────────────────────────────────────────────────────
    def _validate(self, amount_paise: int, fund: str, source: str) -> None:
        if isinstance(amount_paise, bool) or not isinstance(amount_paise, int) or amount_paise <= 0:
            raise InvalidTransactionAmountError()
        if fund not in FUND_TYPES:
            raise WalletFundMismatchError(f"Unknown fund {fund!r}.")
        if source in FORBIDDEN_SOURCES:
            raise WalletFundMismatchError(f"Source {source} cannot be written in this release.")
        fixed = FIXED_FUND_BY_SOURCE.get(source)
        if fixed is not None and fixed != fund:
            raise WalletFundMismatchError(f"Source {source} always moves the {fixed} fund.")
        if fixed is None and source not in CALLER_CHOSEN_FUND_SOURCES:
            raise WalletFundMismatchError(f"Unknown source {source!r}.")

    async def _refuse_real_credit(
        self, user_id: uuid.UUID, amount_paise: int, source: str, reference_id: str | None,
        actor_id: uuid.UUID | None,
    ) -> None:
        await self._audit(
            actor_id or user_id, "WALLET_REAL_CREDIT_DENIED", str(user_id),
            f"source={source} amount_paise={amount_paise} fund=REAL reference_id={reference_id}",
        )
        # Explicit commit: the request is about to fail and get_db() will roll
        # back, but the record of the refused real-money credit must persist.
        await self.wallet_repo.session.commit()
        raise WalletRealFundsDisabledError()

    async def _move(
        self,
        *,
        user_id: uuid.UUID,
        wallet: Wallet,
        txn_type: str,
        amount_paise: int,
        fund: str,
        source: str,
        reference_id: str | None,
        note: str | None,
    ) -> tuple[Wallet, WalletTransaction]:
        if reference_id and await self.wallet_repo.find_transaction_by_reference(reference_id):
            raise DuplicateReferenceError()
        delta = amount_paise if txn_type == "CREDIT" else -amount_paise
        balances = await self.wallet_repo.apply_delta(wallet.id, fund, delta)
        if balances is None:
            raise InsufficientBalanceError()
        real, simulated = balances
        txn = await self.wallet_repo.insert_entry(
            wallet_id=wallet.id, txn_type=txn_type, source=source, fund=fund,
            amount_paise=amount_paise, balance_after_paise=real + simulated,
            fund_balance_after_paise=real if fund == FUND_REAL else simulated,
            reference_id=reference_id, note=note,
        )
        return wallet, txn

    async def credit(
        self,
        user_id: uuid.UUID,
        amount_paise: int,
        *,
        fund: str,
        source: str,
        reference_id: str | None,
        note: str | None = None,
        actor_id: uuid.UUID | None = None,
    ) -> tuple[WalletResponse, WalletTransaction]:
        self._validate(amount_paise, fund, source)
        if fund == FUND_REAL and not real_payments_ready(settings):
            await self._refuse_real_credit(user_id, amount_paise, source, reference_id, actor_id)
        wallet = await self.wallet_repo.get_or_create_for_update(user_id, settings.WALLET_DEFAULT_CURRENCY)
        wallet, txn = await self._move(
            user_id=user_id, wallet=wallet, txn_type="CREDIT", amount_paise=amount_paise,
            fund=fund, source=source, reference_id=reference_id, note=note,
        )
        await self._audit(
            actor_id or user_id, f"WALLET_CREDIT_{source}", str(wallet.id),
            f"amount_paise={amount_paise} fund={fund} reference_id={reference_id}",
        )
        return WalletResponse.from_wallet(wallet), txn

    async def debit(
        self,
        user_id: uuid.UUID,
        amount_paise: int,
        *,
        fund: str,
        source: str,
        reference_id: str | None,
        note: str | None = None,
        actor_id: uuid.UUID | None = None,
        currency: str | None = None,
    ) -> tuple[WalletResponse, WalletTransaction]:
        self._validate(amount_paise, fund, source)
        wallet = await self.wallet_repo.find_by_user_id_for_update(user_id)
        if wallet is None:
            raise WalletNotFoundError()
        if currency is not None and wallet.currency.upper() != currency.upper():
            raise CurrencyMismatchError()
        wallet, txn = await self._move(
            user_id=user_id, wallet=wallet, txn_type="DEBIT", amount_paise=amount_paise,
            fund=fund, source=source, reference_id=reference_id, note=note,
        )
        await self._audit(
            actor_id or user_id, f"WALLET_DEBIT_{source}", str(wallet.id),
            f"amount_paise={amount_paise} fund={fund} reference_id={reference_id}",
        )
        return WalletResponse.from_wallet(wallet), txn

    async def debit_for_ride(
        self, user_id: uuid.UUID, amount_paise: int, ride_id: uuid.UUID, *, fund: str,
        currency: str | None = None,
    ) -> WalletResponse:
        """Settle a ride fare from the fund chosen by the ride's activation
        source. ``currency`` (when given) must equal the wallet currency."""
        response, _ = await self.debit(
            user_id, amount_paise, fund=fund, source=SOURCE_RIDE_FARE,
            reference_id=f"ride:{ride_id}", note=f"Fare for ride {ride_id}", currency=currency,
        )
        return response

    async def admin_adjust(
        self,
        user_id: uuid.UUID,
        amount_paise: int,
        *,
        fund: str,
        reference_id: str,
        note: str | None,
        actor_id: uuid.UUID | None = None,
    ) -> WalletResponse:
        """Signed admin adjustment of one explicit fund (positive credits)."""
        if isinstance(amount_paise, bool) or not isinstance(amount_paise, int) or amount_paise == 0:
            raise InvalidTransactionAmountError()
        meta = f"target_user={user_id} amount_paise={amount_paise} fund={fund} note={note}"
        if amount_paise > 0:
            response, _ = await self.credit(
                user_id, amount_paise, fund=fund, source=SOURCE_ADMIN_ADJUSTMENT,
                reference_id=reference_id, note=note, actor_id=actor_id,
            )
        else:
            await self.wallet_repo.ensure(user_id, settings.WALLET_DEFAULT_CURRENCY)
            response, _ = await self.debit(
                user_id, -amount_paise, fund=fund, source=SOURCE_ADMIN_ADJUSTMENT,
                reference_id=reference_id, note=note, actor_id=actor_id,
            )
        await self._audit(actor_id or user_id, "WALLET_ADMIN_ADJUST", str(response.id), meta)
        return response
