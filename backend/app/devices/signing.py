"""Reference CLIENT-side signer for ``VELO-ECDSA-P256-SHA256-V1``.

Not used by the server. It exists so the test suite and the development
client (scripts/dev_dock_device.py) sign requests exactly as the firmware
does (firmware/esp32_s3/s3_gateway/velo_device_auth.h). Private keys used
with it belong to test fixtures or a developer's local key file, never to
the database.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app.devices.auth import (
    HEADER_CONTENT_SHA256,
    HEADER_KEY_ID,
    HEADER_NONCE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    canonical_request,
)
from app.devices.keys import key_id_for


def sign_request(
    private_key: ec.EllipticCurvePrivateKey,
    method: str,
    path: str,
    body: bytes,
    *,
    query: str = "",
    timestamp: int | None = None,
    nonce: str | None = None,
    key_id: str | None = None,
    content_sha256: str | None = None,
) -> dict[str, str]:
    """Return the five X-Velo-* headers for one request.

    The keyword overrides exist so tests can build deliberately wrong requests.
    """
    ts = str(int(time.time()) if timestamp is None else timestamp)
    nonce = nonce or secrets.token_hex(16)
    key_id = key_id or key_id_for(private_key.public_key())
    digest = content_sha256 or hashlib.sha256(body).hexdigest()
    message = canonical_request(method, path, query, ts, nonce, key_id, digest)
    signature = private_key.sign(message, ec.ECDSA(hashes.SHA256()))
    return {
        HEADER_KEY_ID: key_id,
        HEADER_TIMESTAMP: ts,
        HEADER_NONCE: nonce,
        HEADER_CONTENT_SHA256: digest,
        HEADER_SIGNATURE: base64.b64encode(signature).decode("ascii"),
    }
