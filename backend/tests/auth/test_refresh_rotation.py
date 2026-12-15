"""S-H10: atomic refresh rotation, device binding, reuse grace window."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, update

from app.config import settings
from app.core.security import hash_token
from app.models import AuditLog, RefreshToken

V1 = "/api/v1"


async def _login(client, device: str | None = "dev-1") -> dict:
    headers = {"X-Device-Id": device} if device else {}
    r = await client.post(f"{V1}/auth/login", json={"firebase_id_token": "uid"}, headers=headers)
    return r.json()["data"]


async def _refresh(client, token: str, device: str | None = "dev-1"):
    headers = {"X-Device-Id": device} if device else {}
    return await client.post(f"{V1}/auth/refresh", json={"refresh_token": token}, headers=headers)


async def _family_size(db_session, token: str) -> int:
    family = (await db_session.execute(
        select(RefreshToken.family_id).where(RefreshToken.token_hash == hash_token(token)))).scalar_one()
    return (await db_session.execute(
        select(func.count()).select_from(RefreshToken).where(RefreshToken.family_id == family))).scalar_one()


async def _age_rotation(db_session, token: str, seconds: int) -> None:
    row = (await db_session.execute(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(token)))).scalar_one()
    await db_session.execute(update(RefreshToken).where(RefreshToken.id == row.id).values(
        rotated_at=row.rotated_at - timedelta(seconds=seconds)))
    await db_session.commit()


async def test_rotation_issues_exactly_one_successor(client, db_session):
    s = await _login(client)
    r = await _refresh(client, s["refresh_token"])
    assert r.status_code == 200
    assert await _family_size(db_session, s["refresh_token"]) == 2
    row = (await db_session.execute(select(RefreshToken).where(
        RefreshToken.token_hash == hash_token(s["refresh_token"])))).scalar_one()
    assert row.revoked and row.rotated_at is not None


async def test_replay_within_grace_is_refused_but_family_survives(client, db_session):
    s = await _login(client)
    new = (await _refresh(client, s["refresh_token"])).json()["data"]["refresh_token"]
    replay = await _refresh(client, s["refresh_token"])  # t+~0s, same device
    assert replay.status_code == 401 and replay.json()["error"]["code"] == "AUTH_REFRESH_REUSE"
    assert await _family_size(db_session, s["refresh_token"]) == 2  # no token issued
    assert (await _refresh(client, new)).status_code == 200  # winner still valid


async def test_replay_after_grace_revokes_family(client, db_session):
    s = await _login(client)
    new = (await _refresh(client, s["refresh_token"])).json()["data"]["refresh_token"]
    await _age_rotation(db_session, s["refresh_token"], settings.REFRESH_REUSE_GRACE_SECONDS + 1)
    replay = await _refresh(client, s["refresh_token"])
    assert replay.status_code == 401 and replay.json()["error"]["code"] == "AUTH_REFRESH_REUSE"
    later = await _refresh(client, new)  # the family is dead, including the winner
    assert later.status_code == 401
    assert await _family_size(db_session, s["refresh_token"]) == 2
    actions = [a.action for a in (await db_session.execute(select(AuditLog))).scalars()]
    assert "REFRESH_TOKEN_REUSE" in actions


async def test_replay_from_another_device_within_grace_still_revokes(client, db_session):
    s = await _login(client)
    new = (await _refresh(client, s["refresh_token"])).json()["data"]["refresh_token"]
    r = await _refresh(client, s["refresh_token"], device="attacker")
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_REUSE"
    assert (await _refresh(client, new)).status_code == 401


async def test_bound_token_without_device_header_is_invalid_and_kills_nothing(client, db_session):
    s = await _login(client)
    r = await _refresh(client, s["refresh_token"], device=None)
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_INVALID"
    assert (await _refresh(client, s["refresh_token"])).status_code == 200  # still usable


async def test_wrong_device_revokes_family_and_revocation_persists(client, db_session):
    s = await _login(client)
    r = await _refresh(client, s["refresh_token"], device="dev-2")
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_REUSE"
    db_session.expire_all()
    rows = (await db_session.execute(select(RefreshToken))).scalars().all()
    assert rows and all(t.revoked for t in rows)  # committed despite the rollback
    assert (await _refresh(client, s["refresh_token"])).status_code == 401


async def test_expired_token(client, db_session):
    s = await _login(client)
    past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
    await db_session.execute(update(RefreshToken).values(expires_at=past))
    await db_session.commit()
    r = await _refresh(client, s["refresh_token"])
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_EXPIRED"


async def test_unbound_token_still_rotates(client):
    s = await _login(client, device=None)
    assert (await _refresh(client, s["refresh_token"], device=None)).status_code == 200


async def test_logged_out_token_replay_revokes_family(client, db_session):
    s = await _login(client)
    await client.post(f"{V1}/auth/logout", json={"refresh_token": s["refresh_token"]})
    r = await _refresh(client, s["refresh_token"])
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REFRESH_REUSE"


async def test_deactivated_user_does_not_consume_the_token(client, db_session):
    from app.models import User

    s = await _login(client)
    user = (await db_session.execute(select(User))).scalar_one()
    user.is_active = False
    await db_session.commit()
    r = await _refresh(client, s["refresh_token"])
    assert r.status_code == 403
    db_session.expire_all()
    row = (await db_session.execute(select(RefreshToken))).scalar_one()
    assert row.revoked is False and row.rotated_at is None  # rolled back


@pytest.mark.parametrize("grace", [0])
async def test_grace_zero_disables_the_window(client, db_session, monkeypatch, grace):
    monkeypatch.setattr(settings, "REFRESH_REUSE_GRACE_SECONDS", grace)
    s = await _login(client)
    new = (await _refresh(client, s["refresh_token"])).json()["data"]["refresh_token"]
    await _refresh(client, s["refresh_token"])
    assert (await _refresh(client, new)).status_code == 401
