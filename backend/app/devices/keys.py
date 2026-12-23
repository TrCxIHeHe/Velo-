"""Device public keys: parsing, validation and key ids.

A device key is an ECDSA P-256 key pair generated ON the device. The backend
only ever sees the public half. ``key_id`` is the lowercase hex SHA-256 of
the DER SubjectPublicKeyInfo, which the firmware computes the same way from
its own key (mbedtls_pk_write_pubkey_der).
"""
from __future__ import annotations

import hashlib

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.exceptions import DevicePublicKeyInvalidError

MAX_PUBLIC_KEY_PEM_CHARS = 1024


def load_device_public_key(pem: str) -> ec.EllipticCurvePublicKey:
    """Parse a PEM SubjectPublicKeyInfo and require ECDSA P-256."""
    if not isinstance(pem, str) or len(pem) > MAX_PUBLIC_KEY_PEM_CHARS:
        raise DevicePublicKeyInvalidError()
    try:
        key = serialization.load_pem_public_key(pem.strip().encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError, UnsupportedAlgorithm) as exc:
        raise DevicePublicKeyInvalidError() from exc
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise DevicePublicKeyInvalidError()
    return key


def spki_der(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def canonical_pem(key: ec.EllipticCurvePublicKey) -> str:
    return key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")


def key_id_for(key: ec.EllipticCurvePublicKey) -> str:
    return hashlib.sha256(spki_der(key)).hexdigest()
