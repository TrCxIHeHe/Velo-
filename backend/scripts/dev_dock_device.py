#!/usr/bin/env python3
"""Development tool: act as a dock device without hardware (HW-H01/HW-H03).

    # 1. A local device key (the "device"; the private key stays in this file)
    python scripts/dev_dock_device.py keygen --key .device-keys/dock-a.pem

    # 2. DEVELOPMENT ONLY: register it directly in the local database, ACTIVE.
    #    Refused when ENVIRONMENT is staging/production; real devices are
    #    registered through the admin API (docs/hardware/device-identity-and-auth.md).
    python scripts/dev_dock_device.py register --key .device-keys/dock-a.pem --dock-id <uuid>

    # 3. Send a signed scan exactly as the S3 firmware does
    python scripts/dev_dock_device.py scan --key .device-keys/dock-a.pem --dock-id <uuid> \\
        --image frame.jpg --base-url http://127.0.0.1:8000

Limitations: the key file is an unencrypted PEM on the developer's disk
(mode 0600, under the gitignored backend/.device-keys/). It is a test
credential. Never register a development key for a production dock.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _load_key(path: str):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise SystemExit("The key file must hold an ECDSA P-256 private key.")
    return key


def cmd_keygen(args) -> int:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from app.devices.keys import canonical_pem, key_id_for

    path = Path(args.key)
    if path.exists():
        print(f"REFUSED: {path} exists (never overwrite a key).", file=sys.stderr)
        return 2
    path.parent.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)
    print(f"key id: {key_id_for(key.public_key())}")
    print(canonical_pem(key.public_key()), end="")
    return 0


async def _register(key, dock_id: uuid.UUID, name: str) -> int:
    from datetime import datetime, timezone

    from sqlalchemy import select

    from app.database import AsyncSessionFactory
    from app.devices.keys import canonical_pem, key_id_for
    from app.models.device import DeviceCredential, DockDevice
    from app.models.dock import Dock

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with AsyncSessionFactory() as session:
        if await session.get(Dock, dock_id) is None:
            print(f"No dock {dock_id}.", file=sys.stderr)
            return 1
        live = (await session.execute(
            select(DockDevice).where(DockDevice.dock_id == dock_id, DockDevice.status != "REVOKED")
        )).scalar_one_or_none()
        if live is not None:
            print(f"Dock already has device {live.id} ({live.status}); revoke it first.", file=sys.stderr)
            return 1
        device = DockDevice(id=uuid.uuid4(), dock_id=dock_id, name=name, status="ACTIVE",
                            activated_at=now)
        session.add(device)
        await session.flush()
        public = key.public_key()
        session.add(DeviceCredential(
            device_id=device.id, key_id=key_id_for(public), public_key_pem=canonical_pem(public),
            algorithm="ECDSA_P256_SHA256", status="ACTIVE",
        ))
        await session.commit()
        print(f"device {device.id} ACTIVE on dock {dock_id}, key id {key_id_for(public)}")
    return 0


def cmd_register(args) -> int:
    from scripts._dev_only import refuse_outside_development

    refuse_outside_development()
    return asyncio.run(_register(_load_key(args.key), uuid.UUID(args.dock_id), args.name))


def cmd_scan(args) -> int:
    import httpx

    from app.devices.signing import sign_request

    base = urlsplit(args.base_url)
    if base.scheme != "https" and base.hostname not in LOCAL_HOSTS:
        print("REFUSED: plain HTTP is only allowed to localhost. Use https://.", file=sys.stderr)
        return 2
    body = Path(args.image).read_bytes()
    path = f"{base.path.rstrip('/')}/api/v1/docks/{uuid.UUID(args.dock_id)}/scan"
    headers = {"Content-Type": "image/jpeg", **sign_request(_load_key(args.key), "POST", path, body)}
    url = f"{base.scheme}://{base.netloc}{path}"
    try:
        response = httpx.post(url, headers=headers, content=body, timeout=30)
    except httpx.HTTPError as exc:
        print(f"request failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(response.status_code, response.text)
    return 0 if response.status_code == 200 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("keygen", help="create a P-256 device key file")
    p.add_argument("--key", required=True)
    p.set_defaults(fn=cmd_keygen)
    p = sub.add_parser("register", help="DEVELOPMENT ONLY: register the key as an ACTIVE device")
    p.add_argument("--key", required=True)
    p.add_argument("--dock-id", required=True)
    p.add_argument("--name", default="dev-device")
    p.set_defaults(fn=cmd_register)
    p = sub.add_parser("scan", help="send a signed scan request")
    p.add_argument("--key", required=True)
    p.add_argument("--dock-id", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--base-url", default="http://127.0.0.1:8000")
    p.set_defaults(fn=cmd_scan)
    args = parser.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
