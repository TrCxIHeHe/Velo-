import time
import uuid

import pytest
from jose import jwt

from app.core.exceptions import InvalidTokenError, TokenExpiredError
from app.core.jwt import JWTService


@pytest.fixture
def jwt_service():
    return JWTService()


@pytest.fixture
def user_id():
    return uuid.uuid4()


class TestCreateAccessToken:
    def test_returns_decodable_token(self, jwt_service, user_id):
        token = jwt_service.create_access_token(user_id, "USER")
        assert isinstance(token, str)
        assert len(token) > 0

    def test_payload_contains_sub_and_role(self, jwt_service, user_id):
        from app.config import settings
        token = jwt_service.create_access_token(user_id, "ADMIN")
        payload = jwt.decode(token, settings.JWT_PUBLIC_KEY, algorithms=[settings.JWT_ALGORITHM])
        assert payload["sub"] == str(user_id)
        assert payload["role"] == "ADMIN"
        assert payload["type"] == "access"

    def test_token_has_expiry(self, jwt_service, user_id):
        from app.config import settings
        token = jwt_service.create_access_token(user_id, "USER")
        payload = jwt.decode(token, settings.JWT_PUBLIC_KEY, algorithms=[settings.JWT_ALGORITHM])
        assert "exp" in payload
        assert payload["exp"] > time.time()


class TestDecodeAccessToken:
    def test_valid_token_returns_payload(self, jwt_service, user_id):
        token = jwt_service.create_access_token(user_id, "USER")
        payload = jwt_service.decode_access_token(token)
        assert payload["sub"] == str(user_id)
        assert payload["role"] == "USER"

    def test_tampered_token_raises_invalid(self, jwt_service, user_id):
        token = jwt_service.create_access_token(user_id, "USER")
        tampered = token[:-5] + "XXXXX"
        with pytest.raises(InvalidTokenError):
            jwt_service.decode_access_token(tampered)

    def test_garbage_string_raises_invalid(self, jwt_service):
        with pytest.raises(InvalidTokenError):
            jwt_service.decode_access_token("not.a.token")

    def test_wrong_type_raises_invalid(self, jwt_service, user_id):
        """A token with type != 'access' must be rejected."""
        from datetime import datetime, timedelta, timezone

        from app.config import settings
        payload = {
            "sub": str(user_id),
            "role": "USER",
            "type": "refresh",  # wrong
            "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
        }
        token = jwt.encode(
            payload, settings.JWT_PRIVATE_KEY.get_secret_value(), algorithm=settings.JWT_ALGORITHM,
            headers={"kid": settings.JWT_KEY_ID},
        )
        with pytest.raises(InvalidTokenError):
            jwt_service.decode_access_token(token)


def _claims(user_id):
    from datetime import datetime, timedelta, timezone
    return {
        "sub": str(user_id), "role": "USER", "type": "access",
        "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
    }


class TestKeyRotation:
    """S-H01: tokens from any other key (e.g. the historical committed dev
    key, or a rotated-out key) are rejected; the configured key is accepted."""

    def test_token_carries_configured_kid(self, jwt_service, user_id):
        from app.config import settings
        token = jwt_service.create_access_token(user_id, "USER")
        assert jwt.get_unverified_header(token)["kid"] == settings.JWT_KEY_ID

    def test_token_signed_by_other_key_with_same_kid_rejected(self, jwt_service, user_id):
        from app.config import _generate_ephemeral_rsa_pair, settings
        old_private, _ = _generate_ephemeral_rsa_pair()
        token = jwt.encode(_claims(user_id), old_private, algorithm="RS256",
                           headers={"kid": settings.JWT_KEY_ID})
        with pytest.raises(InvalidTokenError):
            jwt_service.decode_access_token(token)

    def test_token_with_wrong_or_missing_kid_rejected(self, jwt_service, user_id):
        from app.config import settings
        for headers in ({"kid": "retired-key"}, None):
            token = jwt.encode(_claims(user_id), settings.JWT_PRIVATE_KEY.get_secret_value(), algorithm="RS256", headers=headers)
            with pytest.raises(InvalidTokenError):
                jwt_service.decode_access_token(token)

    def test_hs256_alg_confusion_rejected(self, jwt_service, user_id):
        from app.config import settings
        token = jwt.encode(_claims(user_id), "secret", algorithm="HS256",
                           headers={"kid": settings.JWT_KEY_ID})
        with pytest.raises(InvalidTokenError):
            jwt_service.decode_access_token(token)

    def test_rotation_invalidates_previous_tokens(self, jwt_service, user_id, monkeypatch):
        from pydantic import SecretStr

        from app.config import _generate_ephemeral_rsa_pair, settings
        issued = jwt_service.create_access_token(user_id, "USER")
        new_private, new_public = _generate_ephemeral_rsa_pair()
        monkeypatch.setattr(settings, "JWT_PRIVATE_KEY", SecretStr(new_private))
        monkeypatch.setattr(settings, "JWT_PUBLIC_KEY", new_public)
        monkeypatch.setattr(settings, "JWT_KEY_ID", "rotated-k2")
        with pytest.raises(InvalidTokenError):
            jwt_service.decode_access_token(issued)
        fresh = jwt_service.create_access_token(user_id, "USER")
        assert jwt_service.decode_access_token(fresh)["sub"] == str(user_id)
