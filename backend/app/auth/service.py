import uuid
from datetime import datetime, timedelta, timezone

from app.audit.repository import AuditLogRepository
from app.auth.repository import RefreshTokenRepository, UserRepository
from app.auth.schemas import SessionResponse, TokenPairResponse, UserResponse
from app.config import settings
from app.core.exceptions import (
    RefreshTokenExpiredError,
    RefreshTokenInvalidError,
    RefreshTokenReuseError,
    UserDeactivatedError,
    UserNotFoundError,
)
from app.core.firebase import FirebaseService
from app.core.jwt import JWTService
from app.core.security import generate_raw_token, hash_token


def _utcnow() -> datetime:
    """Return current UTC time as a naive datetime (no tzinfo).

    Stored datetimes are naive UTC throughout (SQLAlchemy default).
    SQLite returns naive datetimes; PostgreSQL with timezone=True returns
    aware datetimes. We normalise all comparisons to naive UTC here so the
    service layer works correctly against both drivers.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _strip_tz(dt: datetime) -> datetime:
    """Return a naive UTC datetime regardless of whether dt has tzinfo."""
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


class AuthService:
    def __init__(
        self,
        user_repo: UserRepository,
        token_repo: RefreshTokenRepository,
        firebase: FirebaseService,
        jwt: JWTService,
        audit_repo: AuditLogRepository,
    ) -> None:
        self.user_repo = user_repo
        self.token_repo = token_repo
        self.firebase = firebase
        self.jwt = jwt
        self.audit_repo = audit_repo

    # ── Login ─────────────────────────────────────────────────────────────────

    async def login(self, firebase_id_token: str, device_id: str | None = None) -> SessionResponse:
        # 1. Verify Firebase token. phone_number comes from the token claim —
        #    never from client input. Raises on invalid/expired token.
        verified = self.firebase.verify_id_token(firebase_id_token)
        firebase_uid: str = verified["uid"]
        phone_number: str = verified["phone_number"]

        # 2. Find or create user.
        user = await self.user_repo.find_by_firebase_uid(firebase_uid)
        if user is None:
            user = await self.user_repo.create(firebase_uid, phone_number)

        if not user.is_active:
            raise UserDeactivatedError()

        # 3. Issue access token.
        access_token = self.jwt.create_access_token(user.id, user.role)

        # 4. Issue refresh token — new family for each login.
        raw_refresh = generate_raw_token()
        family_id = uuid.uuid4()
        expires_at = _utcnow() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
        await self.token_repo.create(
            user.id, hash_token(raw_refresh), expires_at, family_id, device_id=device_id
        )

        await self.audit_repo.log(user.id, "USER_LOGIN", "user", str(user.id))

        return SessionResponse(
            access_token=access_token,
            refresh_token=raw_refresh,
            user=UserResponse.model_validate(user),
        )

    # ── Refresh ───────────────────────────────────────────────────────────────

    async def refresh(self, raw_refresh_token: str, device_id: str | None = None) -> TokenPairResponse:
        """Rotate a refresh token (S-H10).

        ``consume()`` is one conditional UPDATE, so a token rotates at most
        once even under concurrent requests. When it does not match, the
        stored row is classified:

        | case                                         | result                         |
        |----------------------------------------------|--------------------------------|
        | not found                                    | AUTH_REFRESH_INVALID           |
        | bound token, X-Device-Id missing             | AUTH_REFRESH_INVALID (no kill) |
        | bound token, different device                | family revoked, REUSE          |
        | unrevoked but expired                        | AUTH_REFRESH_EXPIRED           |
        | rotated <= REFRESH_REUSE_GRACE_SECONDS ago,  | AUTH_REFRESH_REUSE, family     |
        |   same device (a concurrent loser)           |   kept (no tokens issued)      |
        | any other revoked token                      | family revoked, REUSE          |

        Family revocation is committed explicitly before raising, so it
        survives the request's rollback.
        """
        token_hash = hash_token(raw_refresh_token)
        now = _utcnow()
        record = await self.token_repo.consume(token_hash, device_id, now)
        if record is None:
            await self._refuse_refresh(token_hash, device_id, now)

        user = await self.user_repo.find_by_id(record.user_id)
        if not user or not user.is_active:
            raise UserDeactivatedError()  # rollback un-consumes the token

        # New token in the same family and transaction; carry the device id
        # forward (or bind it now if the old token was unbound).
        raw_new = generate_raw_token()
        await self.token_repo.create(
            user.id,
            hash_token(raw_new),
            now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
            record.family_id,
            device_id=record.device_id or device_id,
        )
        access_token = self.jwt.create_access_token(user.id, user.role)
        await self.audit_repo.log(user.id, "TOKEN_REFRESH", "refresh_token", str(record.id))
        return TokenPairResponse(access_token=access_token, refresh_token=raw_new)

    async def _refuse_refresh(self, token_hash: str, device_id: str | None, now: datetime) -> None:
        record = await self.token_repo.find_by_hash(token_hash)
        if record is None:
            raise RefreshTokenInvalidError()
        if record.device_id is not None and device_id is None:
            # A bound token without its device header: refuse, but do not let
            # a header-less request kill the legitimate session.
            raise RefreshTokenInvalidError()
        if record.device_id is not None and record.device_id != device_id:
            await self._revoke_family(record, "REFRESH_DEVICE_MISMATCH")
        if not record.revoked and _strip_tz(record.expires_at) <= now:
            raise RefreshTokenExpiredError()
        grace = timedelta(seconds=settings.REFRESH_REUSE_GRACE_SECONDS)
        if (
            record.rotated_at is not None
            and now - _strip_tz(record.rotated_at) <= grace
            and record.device_id == device_id
        ):
            # Same device, just after a successful rotation: almost always the
            # client's own concurrent refresh. No tokens are issued; the
            # family survives so the winner's token keeps working.
            raise RefreshTokenReuseError()
        await self._revoke_family(record, "REFRESH_TOKEN_REUSE")

    async def _revoke_family(self, record, action: str) -> None:
        await self.token_repo.revoke_family(record.family_id)
        await self.audit_repo.log(record.user_id, action, "refresh_token", str(record.id))
        # Explicit commit: the request fails with 401 and get_db() rolls back,
        # but the family revocation must persist.
        await self.token_repo.session.commit()
        raise RefreshTokenReuseError()

    # ── Logout ────────────────────────────────────────────────────────────────

    async def logout(self, raw_refresh_token: str) -> None:
        """Revoke the presented refresh token.

        Idempotent: silently succeeds if the token is already revoked or not found,
        so the client can always treat logout as successful.
        """
        token_hash = hash_token(raw_refresh_token)
        record = await self.token_repo.find_by_hash(token_hash)
        if record and not record.revoked:
            await self.token_repo.revoke(record.id)
            await self.audit_repo.log(record.user_id, "USER_LOGOUT", "refresh_token", str(record.id))

    # ── Profile ───────────────────────────────────────────────────────────────

    async def get_me(self, user_id: uuid.UUID) -> UserResponse:
        user = await self.user_repo.find_by_id(user_id)
        if not user:
            raise UserNotFoundError()
        return UserResponse.model_validate(user)

    async def update_name(self, user_id: uuid.UUID, name: str) -> UserResponse:
        user = await self.user_repo.update_name(user_id, name)
        if not user:
            raise UserNotFoundError()
        return UserResponse.model_validate(user)
