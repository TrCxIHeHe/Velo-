"""
Top up the Velo test user's wallet and write the corresponding ledger entry.

Default test user:
    +919876500000

Run from backend/:
    python scripts/topup_user_by_phone.py
    python scripts/topup_user_by_phone.py --amount 1000
    python scripts/topup_user_by_phone.py --phone +919876500000 --amount 500
"""

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from decimal import Decimal

from sqlalchemy import select

from app.audit.repository import AuditLogRepository
from app.core.money import to_paise
from app.database import AsyncSessionFactory
from app.models.user import User
from app.wallet.funds import FUND_SIMULATED, SOURCE_ADMIN_ADJUSTMENT
from app.wallet.repository import WalletRepository
from app.wallet.service import WalletService
from scripts._dev_only import refuse_outside_development

DEFAULT_PHONE = "+919876500000"
DEFAULT_AMOUNT = 1000.0


async def top_up(phone: str, amount: float) -> None:
    refuse_outside_development()
    if amount <= 0:
        raise ValueError("amount must be greater than 0")

    async with AsyncSessionFactory() as session:
        result = await session.execute(
            select(User).where(User.phone_number == phone)
        )
        user = result.scalar_one_or_none()

        if user is None:
            raise RuntimeError(f"No user found with phone {phone}")

        # Demo credit through the real wallet service: SIMULATED fund only.
        amount_paise = to_paise(Decimal(str(amount)))
        service = WalletService(WalletRepository(session), AuditLogRepository(session))
        wallet, transaction = await service.credit(
            user.id, amount_paise, fund=FUND_SIMULATED, source=SOURCE_ADMIN_ADJUSTMENT,
            reference_id=f"manual-topup:{uuid.uuid4()}", note="Development/test demo credit (simulated)",
        )
        await session.commit()

        print("Demo credit added (SIMULATED fund, not real money)")
        print(f"  User:        {user.name or '(unnamed)'}")
        print(f"  Phone:       {user.phone_number}")
        print(f"  Wallet ID:   {wallet.id}")
        print(f"  Credit:      {amount_paise} paise")
        print(f"  Simulated:   {wallet.simulated_balance_paise} paise")
        print(f"  Real:        {wallet.real_balance_paise} paise")
        print(f"  Transaction: {transaction.id}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Top up a Velo development wallet")
    parser.add_argument("--phone", default=DEFAULT_PHONE)
    parser.add_argument("--amount", type=float, default=DEFAULT_AMOUNT)
    args = parser.parse_args()

    try:
        asyncio.run(top_up(args.phone, args.amount))
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
