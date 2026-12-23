"""S-H02: ride tokens signed with any secret other than the configured one
(including the historical committed development secret) are rejected."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from jose import jwt

from app.config import KNOWN_DEV_RIDE_TOKEN_SECRETS, settings
from tests.devices.support import create_device, create_dock, post_confirm


def _legacy_ride_jwt(secret: str, dock_id: uuid.UUID) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(uuid.uuid4()), "dock_id": str(dock_id), "type": "ride",
            "jti": str(uuid.uuid4()), "iat": now, "exp": now + timedelta(seconds=30),
        },
        secret,
        algorithm="HS256",
    )


def test_configured_secret_is_not_a_known_value():
    assert settings.RIDE_TOKEN_SECRET.get_secret_value() not in KNOWN_DEV_RIDE_TOKEN_SECRETS


@pytest.mark.parametrize("old_secret", sorted(KNOWN_DEV_RIDE_TOKEN_SECRETS))
async def test_token_signed_with_old_secret_rejected(client, db_session, hardware_enabled, old_secret):
    device = await create_device(db_session, await create_dock(db_session))
    token = _legacy_ride_jwt(old_secret, device.dock_id)
    resp = await post_confirm(client, device, {"ride_token": token, "dock_id": str(device.dock_id)})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "RIDE_TOKEN_INVALID"
