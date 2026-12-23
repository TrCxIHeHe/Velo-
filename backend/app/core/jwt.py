import uuid
from datetime import datetime, timedelta, timezone

from jose import JWTError, jwt

from app.config import settings
from app.core.exceptions import InvalidTokenError, TokenExpiredError

# Pinned: never taken from the token header (prevents alg-confusion).
_ACCESS_TOKEN_ALGORITHMS = ["RS256"]


class JWTService:
    """Encodes and decodes JWT access tokens.

    Refresh tokens are NOT JWTs — they are opaque random strings stored
    as SHA-256 hashes in the database. Only access tokens are JWTs.

    Every token carries the configured ``kid`` header; verification rejects
    tokens whose ``kid`` differs, so a rotated-out key (including the
    historical committed development key) can never be accepted.
    """

    def create_access_token(self, user_id: uuid.UUID, role: str) -> str:
        now = datetime.now(timezone.utc)
        payload = {
            "sub": str(user_id),
            "role": role,
            "type": "access",
            "jti": str(uuid.uuid4()),  # unique id — guarantees distinct tokens
            "iat": now,
            "exp": now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
        }
        return jwt.encode(
            payload,
            settings.JWT_PRIVATE_KEY.get_secret_value(),
            algorithm=_ACCESS_TOKEN_ALGORITHMS[0],
            headers={"kid": settings.JWT_KEY_ID},
        )

    def decode_access_token(self, token: str) -> dict:
        """Returns payload dict with 'sub' (user_id str) and 'role'.

        Raises TokenExpiredError or InvalidTokenError — never raw jose errors.
        """
        try:
            header = jwt.get_unverified_header(token)
        except JWTError as exc:
            raise InvalidTokenError() from exc
        if header.get("kid") != settings.JWT_KEY_ID:
            raise InvalidTokenError()
        try:
            payload = jwt.decode(
                token,
                settings.JWT_PUBLIC_KEY,
                algorithms=_ACCESS_TOKEN_ALGORITHMS,
            )
        except JWTError as exc:
            if "expired" in str(exc).lower():
                raise TokenExpiredError() from exc
            raise InvalidTokenError() from exc
        if payload.get("type") != "access":
            raise InvalidTokenError()
        return payload
