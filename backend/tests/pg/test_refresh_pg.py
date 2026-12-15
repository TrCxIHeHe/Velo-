"""S-H10 on PostgreSQL: concurrent refreshes rotate exactly once."""
import asyncio

from sqlalchemy import func, select

from app.audit.repository import AuditLogRepository
from app.auth.repository import RefreshTokenRepository, UserRepository
from app.auth.service import AuthService
from app.core.exceptions import AppException, RefreshTokenReuseError
from app.core.jwt import JWTService
from app.models import RefreshToken
from tests.pg.pg_support import requires_pg

pytestmark = requires_pg


class _Firebase:
    def verify_id_token(self, _token):
        return {"uid": "pg-refresh-uid", "phone_number": "+919800000001"}


def _auth(s) -> AuthService:
    return AuthService(UserRepository(s), RefreshTokenRepository(s), _Firebase(), JWTService(), AuditLogRepository(s))


async def _run(factory, fn):
    async with factory() as s:
        try:
            result = await fn(s)
            await s.commit()
            return result
        except AppException as exc:
            await s.rollback()
            return exc


async def test_five_concurrent_refreshes_rotate_once(pg_factory):
    session = await _run(pg_factory, lambda s: _auth(s).login("t", device_id="dev-1"))
    results = await asyncio.gather(*[
        _run(pg_factory, lambda s: _auth(s).refresh(session.refresh_token, device_id="dev-1")) for _ in range(5)
    ])
    winners = [r for r in results if not isinstance(r, Exception)]
    losers = [r for r in results if isinstance(r, Exception)]
    assert len(winners) == 1 and len(losers) == 4
    assert all(isinstance(r, RefreshTokenReuseError) for r in losers)
    async with pg_factory() as s:
        count = (await s.execute(select(func.count()).select_from(RefreshToken))).scalar_one()
    assert count == 2  # the login token + exactly one successor
    # Concurrent losers were inside the grace window: the family survives.
    again = await _run(pg_factory, lambda s: _auth(s).refresh(winners[0].refresh_token, device_id="dev-1"))
    assert not isinstance(again, Exception)
