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


# ── Strict RS256-only verification (alg confusion) ───────────────────────────
# The verifier pins algorithms=["RS256"] and never trusts the token header.
# These forge tokens by hand (python-jose itself refuses some of these keys
# as HMAC secrets) so the checks do not depend on the library's own key
# guards, including the DER-key gap in python-jose <= 3.5.0
# (PYSEC-2026-4298 / GHSA-3qf3-8w2g-rqmx).

def _b64url(raw: bytes) -> bytes:
    import base64
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def _forge(claims: dict, header: dict, key: bytes | None) -> str:
    """Build a compact JWS. ``key=None`` means an empty signature (alg=none)."""
    import hashlib
    import hmac
    import json

    def enc(obj):
        return _b64url(json.dumps(obj, separators=(",", ":"), default=str).encode())

    serializable = {k: (int(v.timestamp()) if hasattr(v, "timestamp") else v) for k, v in claims.items()}
    signing_input = enc(header) + b"." + enc(serializable)
    sig = b"" if key is None else _b64url(hmac.new(key, signing_input, hashlib.sha256).digest())
    return (signing_input + b"." + sig).decode()


def _public_key_der() -> bytes:
    from cryptography.hazmat.primitives import serialization

    from app.config import settings
    public = serialization.load_pem_public_key(settings.JWT_PUBLIC_KEY.encode())
    return public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


class TestRS256Only:
    def test_verifier_pins_rs256_only(self):
        from app.core import jwt as jwt_module
        assert jwt_module._ACCESS_TOKEN_ALGORITHMS == ["RS256"]

    @pytest.mark.parametrize("key_form", ["pem", "der"])
    def test_hs256_signed_with_server_public_key_rejected(self, jwt_service, user_id, key_form):
        """Classic alg confusion: HMAC keyed with the (public) verification key."""
        from app.config import settings
        key = settings.JWT_PUBLIC_KEY.encode() if key_form == "pem" else _public_key_der()
        token = _forge(_claims(user_id), {"alg": "HS256", "typ": "JWT", "kid": settings.JWT_KEY_ID}, key)
        with pytest.raises(InvalidTokenError):
            jwt_service.decode_access_token(token)

    @pytest.mark.parametrize("alg", ["none", "None", "NONE"])
    def test_unsigned_alg_none_rejected(self, jwt_service, user_id, alg):
        from app.config import settings
        token = _forge(_claims(user_id), {"alg": alg, "typ": "JWT", "kid": settings.JWT_KEY_ID}, None)
        with pytest.raises(InvalidTokenError):
            jwt_service.decode_access_token(token)


class TestRS256OnlyApi:
    async def test_hs256_forged_admin_token_is_401(self, client, admin_headers):
        """A real ADMIN works with its RS256 token; the same identity forged with
        HS256 (keyed with the server's public key) is refused before any role check."""
        from app.config import settings
        ok = await client.get("/api/v1/admin/stats/dashboard", headers=admin_headers)
        assert ok.status_code == 200
        admin_id = jwt.get_unverified_claims(admin_headers["Authorization"].split()[1])["sub"]
        claims = _claims(uuid.UUID(admin_id)) | {"role": "ADMIN"}
        for key in (settings.JWT_PUBLIC_KEY.encode(), _public_key_der()):
            forged = _forge(claims, {"alg": "HS256", "typ": "JWT", "kid": settings.JWT_KEY_ID}, key)
            r = await client.get("/api/v1/admin/stats/dashboard", headers={"Authorization": f"Bearer {forged}"})
            assert r.status_code == 401
