"""Device request authentication (HW-H01).

Scheme ``VELO-ECDSA-P256-SHA256-V1``. Full contract, including the canonical
request and every error, in docs/hardware/device-identity-and-auth.md.

Headers sent by the device::

    X-Velo-Key-Id          64 lowercase hex: SHA-256 of the device's DER SPKI
    X-Velo-Timestamp       unix seconds (decimal)
    X-Velo-Nonce           32 lowercase hex (16 random bytes), never reused
    X-Velo-Content-SHA256  64 lowercase hex: SHA-256 of the exact body bytes
    X-Velo-Signature       base64 (standard alphabet) of the DER ECDSA signature

Canonical request (ASCII, fields joined by a single LF, no trailing LF)::

    VELO-ECDSA-P256-SHA256-V1
    <METHOD>                 uppercase
    <path>                   raw request path as sent, no query
    <query>                  raw query string without '?', empty if none
    <timestamp>
    <nonce>
    <key id>
    <content sha256>

The signature is ECDSA P-256 over SHA-256(canonical request).

Order of checks (cheap and header-only first; no request body is read here):

1. HTTPS (staging/production).
2. Header syntax.
3. Timestamp window (``DEVICE_AUTH_MAX_SKEW_SECONDS``).
4. Credential lookup by key id, then signature verification.
5. Credential/device status.
6. Nonce single-use (Redis, fail closed).

The body digest is checked later, once the (size-bounded) body has been read:
``verify_body_digest``.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import Request
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.exceptions import (
    DeviceAuthInvalidError,
    DeviceAuthReplayError,
    DeviceAuthTimestampError,
    DeviceAuthUnavailableError,
    DeviceHttpsRequiredError,
    DeviceInactiveError,
    DevicePublicKeyInvalidError,
    DeviceRateLimitedError,
)
from app.devices.keys import load_device_public_key
from app.models.device import DeviceCredential, DockDevice

logger = logging.getLogger(__name__)

AUTH_SCHEME = "VELO-ECDSA-P256-SHA256-V1"

HEADER_KEY_ID = "X-Velo-Key-Id"
HEADER_TIMESTAMP = "X-Velo-Timestamp"
HEADER_NONCE = "X-Velo-Nonce"
HEADER_CONTENT_SHA256 = "X-Velo-Content-SHA256"
HEADER_SIGNATURE = "X-Velo-Signature"

_HEX64 = re.compile(r"[0-9a-f]{64}")
_HEX32 = re.compile(r"[0-9a-f]{32}")
_TIMESTAMP = re.compile(r"[0-9]{1,12}")
# DER ECDSA P-256 signatures are 8..72 bytes -> at most 96 base64 chars.
_BASE64 = re.compile(r"[A-Za-z0-9+/]{8,96}={0,2}")

NONCE_KEY_PREFIX = "velo:device_nonce"
RATE_KEY_PREFIX = "velo:device_rl"


def canonical_request(
    method: str,
    path: str,
    query: str,
    timestamp: str,
    nonce: str,
    key_id: str,
    content_sha256: str,
) -> bytes:
    return (
        f"{AUTH_SCHEME}\n{method.upper()}\n{path}\n{query}\n{timestamp}\n{nonce}\n"
        f"{key_id}\n{content_sha256}"
    ).encode("ascii")


@dataclass(frozen=True)
class DeviceAuthHeaders:
    key_id: str
    timestamp: str
    nonce: str
    content_sha256: str
    signature: bytes


@dataclass
class AuthenticatedDevice:
    device: DockDevice
    credential: DeviceCredential
    content_sha256: str

    @property
    def device_id(self) -> uuid.UUID:
        return self.device.id

    @property
    def dock_id(self) -> uuid.UUID:
        return self.device.dock_id

    @property
    def key_id(self) -> str:
        return self.credential.key_id


def _reject(reason: str, key_id: str | None = None) -> DeviceAuthInvalidError:
    # Never log signatures, nonces or bodies. A key id names a public key.
    logger.warning(
        "[DEVICE-AUTH] rejected: %s (key_id=%s)", reason, (key_id or "-")[:16]
    )
    return DeviceAuthInvalidError()


def parse_auth_headers(headers: Mapping[str, str]) -> DeviceAuthHeaders:
    values = {
        name: headers.get(name)
        for name in (
            HEADER_KEY_ID, HEADER_TIMESTAMP, HEADER_NONCE, HEADER_CONTENT_SHA256, HEADER_SIGNATURE
        )
    }
    if any(v is None for v in values.values()):
        raise _reject("missing authentication header(s)")
    key_id = values[HEADER_KEY_ID]
    if not _HEX64.fullmatch(key_id):
        raise _reject("malformed key id")
    if not _TIMESTAMP.fullmatch(values[HEADER_TIMESTAMP]):
        raise _reject("malformed timestamp", key_id)
    if not _HEX32.fullmatch(values[HEADER_NONCE]):
        raise _reject("malformed nonce", key_id)
    if not _HEX64.fullmatch(values[HEADER_CONTENT_SHA256]):
        raise _reject("malformed content digest", key_id)
    raw_signature = values[HEADER_SIGNATURE]
    if not _BASE64.fullmatch(raw_signature):
        raise _reject("malformed signature encoding", key_id)
    try:
        signature = base64.b64decode(raw_signature, validate=True)
    except (binascii.Error, ValueError):
        raise _reject("malformed signature encoding", key_id) from None
    return DeviceAuthHeaders(
        key_id=key_id,
        timestamp=values[HEADER_TIMESTAMP],
        nonce=values[HEADER_NONCE],
        content_sha256=values[HEADER_CONTENT_SHA256],
        signature=signature,
    )


def _request_path_and_query(request: Request) -> tuple[str, str]:
    # raw_path: the path exactly as sent (percent-encoding preserved), which
    # is what the device signed. Some ASGI servers include the query in it.
    raw_path = request.scope.get("raw_path")
    if raw_path:
        path = raw_path.split(b"?", 1)[0].decode("latin-1")
    else:
        path = request.scope.get("path", "")
    query = (request.scope.get("query_string") or b"").decode("latin-1")
    return path, query


def _https_required() -> bool:
    return settings.is_strict


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def authenticate_device_request(
    request: Request,
    session: AsyncSession,
    redis,
    *,
    now: float | None = None,
) -> AuthenticatedDevice:
    """Authenticate a device request from its headers. Reads no body."""
    if _https_required() and request.url.scheme != "https":
        logger.warning("[DEVICE-AUTH] rejected: plain HTTP in %s", settings.ENVIRONMENT)
        raise DeviceHttpsRequiredError()

    parsed = parse_auth_headers(request.headers)

    now = time.time() if now is None else now
    if abs(now - int(parsed.timestamp)) > settings.DEVICE_AUTH_MAX_SKEW_SECONDS:
        logger.warning(
            "[DEVICE-AUTH] rejected: timestamp outside window (key_id=%s)", parsed.key_id[:16]
        )
        raise DeviceAuthTimestampError()

    row = (
        await session.execute(
            select(DeviceCredential, DockDevice)
            .join(DockDevice, DockDevice.id == DeviceCredential.device_id)
            .where(DeviceCredential.key_id == parsed.key_id)
        )
    ).first()
    if row is None:
        raise _reject("unknown key id", parsed.key_id)
    credential, device = row

    path, query = _request_path_and_query(request)
    message = canonical_request(
        request.method, path, query, parsed.timestamp, parsed.nonce, parsed.key_id,
        parsed.content_sha256,
    )
    try:
        public_key = load_device_public_key(credential.public_key_pem)
        public_key.verify(parsed.signature, message, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, DevicePublicKeyInvalidError):
        raise _reject("bad signature", parsed.key_id) from None

    # Status checks come after verification. A revoked key may be compromised,
    # so its holder gets the same generic answer as an unknown key.
    if credential.status != "ACTIVE":
        raise _reject("credential revoked", parsed.key_id)
    if credential.expires_at is not None and credential.expires_at <= _utcnow_naive():
        raise _reject("credential expired", parsed.key_id)
    if device.status == "REVOKED":
        raise _reject("device revoked", parsed.key_id)
    if device.status != "ACTIVE":
        logger.warning(
            "[DEVICE-AUTH] rejected: device %s is %s", device.id, device.status
        )
        raise DeviceInactiveError()

    nonce_key = f"{NONCE_KEY_PREFIX}:{parsed.key_id}:{parsed.nonce}"
    ttl = 2 * settings.DEVICE_AUTH_MAX_SKEW_SECONDS + 60
    try:
        fresh = await redis.set(nonce_key, "1", nx=True, ex=ttl)
    except (RedisError, OSError):
        logger.error("[DEVICE-AUTH] nonce store unavailable; refusing device request")
        raise DeviceAuthUnavailableError() from None
    if not fresh:
        logger.warning("[DEVICE-AUTH] rejected: replayed nonce (device=%s)", device.id)
        raise DeviceAuthReplayError()

    return AuthenticatedDevice(
        device=device, credential=credential, content_sha256=parsed.content_sha256
    )


def verify_body_digest(body: bytes, auth: AuthenticatedDevice) -> None:
    actual = hashlib.sha256(body).hexdigest()
    if not hmac.compare_digest(actual, auth.content_sha256):
        raise _reject("body digest mismatch", auth.key_id)


async def enforce_device_rate_limit(
    redis, auth: AuthenticatedDevice, route: str, *, now: float | None = None
) -> None:
    """Fixed one-minute window per device and route. Fails closed."""
    now = time.time() if now is None else now
    window = int(now // 60)
    key = f"{RATE_KEY_PREFIX}:{route}:{auth.device_id}:{window}"
    try:
        pipe = redis.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, 120)
        count, _ = await pipe.execute()
    except (RedisError, OSError):
        logger.error("[DEVICE-AUTH] rate-limit store unavailable; refusing device request")
        raise DeviceAuthUnavailableError() from None
    if int(count) > settings.DEVICE_RATE_LIMIT_PER_MINUTE:
        logger.warning("[DEVICE-AUTH] rate limited: device=%s route=%s", auth.device_id, route)
        raise DeviceRateLimitedError(retry_after_seconds=60 - int(now % 60))


def mark_device_seen(auth: AuthenticatedDevice) -> None:
    """Record use. Call only after the request has passed validation."""
    now = _utcnow_naive()
    auth.device.last_seen_at = now
    auth.credential.last_used_at = now
