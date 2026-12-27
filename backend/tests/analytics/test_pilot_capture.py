"""Enrollment API, operator actions and CLI (SQLite)."""
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.analytics import cli, service
from app.models import AnalyticsPilot, AnalyticsPrompt, AnalyticsRider, Dock

HEADER = "phone,channel,evidence,sent_at,campaign\n"
URL = "/api/v1/pilot/me"


@pytest.fixture
async def pilot(db_session):
    docks = [Dock(id=uuid.uuid4(), name=n, location_lat=1, location_lng=1) for n in ("A", "B")]
    db_session.add_all(docks)
    await db_session.commit()
    created = await service.create_pilot(
        db_session, name="P", dock_a=docks[0].id, dock_b=docks[1].id, start=service.ist_today())
    await db_session.commit()
    return created


async def test_status_without_pilot(client, auth_headers):
    data = (await client.get(URL, headers=auth_headers)).json()["data"]
    assert data == {"pilot_active": False, "enrolled": False, "referral_code": None}
    r = await client.post(URL, headers=auth_headers, json={"campus": "BMSCE", "source": "OTHER"})
    assert r.status_code == 404


async def test_requires_login(client):
    assert (await client.get(URL)).status_code == 401


async def test_enroll_once_then_refer(client, pilot, auth_headers, other_auth_headers, db_session):
    r = await client.post(URL, headers=auth_headers, json={"campus": "BMSCE", "source": "DOCK_OBSERVED"})
    assert r.status_code == 201
    code = r.json()["data"]["referral_code"]
    assert len(code) == 6

    again = await client.post(URL, headers=auth_headers, json={"campus": "BMSCE", "source": "OTHER"})
    assert again.status_code == 409  # first answer is locked

    bad = await client.post(URL, headers=other_auth_headers,
                            json={"campus": "BMSCE", "source": "PEER_REFERRAL", "referral_code": "NOPE00"})
    assert bad.json()["error"]["code"] == "PILOT_INVALID_REFERRAL"
    stray = await client.post(URL, headers=other_auth_headers,
                              json={"campus": "BMSCE", "source": "OTHER", "referral_code": code})
    assert stray.status_code == 422
    ok = await client.post(URL, headers=other_auth_headers, json={
        "campus": "BMSCE", "source": "PEER_REFERRAL", "referral_code": f" {code.lower()} "})
    assert ok.status_code == 201
    riders = (await db_session.execute(select(AnalyticsRider))).scalars().all()
    assert sorted(x.referred_by is None for x in riders) == [False, True]
    assert all(x.verification == "PENDING" for x in riders)


@pytest.mark.parametrize("body", [{"campus": "MIT", "source": "OTHER"}, {"campus": "BMSCE", "source": "TV"}, {}])
async def test_bad_choices(client, pilot, auth_headers, body):
    assert (await client.post(URL, headers=auth_headers, json=body)).status_code == 422


async def test_pilot_rules(db_session, pilot):
    with pytest.raises(service.PilotError, match="Close the active pilot"):
        await service.create_pilot(db_session, name="Q", dock_a=pilot.dock_a_id, dock_b=pilot.dock_b_id,
                                   start=service.ist_today())
    with pytest.raises(service.PilotError, match="different"):
        await service.create_pilot(db_session, name="Q", dock_a=pilot.dock_a_id, dock_b=pilot.dock_a_id,
                                   start=service.ist_today())


async def test_import_is_all_or_nothing_idempotent_and_upgrades(db_session, pilot, existing_user):
    phone = existing_user.phone_number
    row = f"{phone},whatsapp,sent,2026-01-05T08:00:00+05:30,mon\n"
    bad = HEADER + row + "+910000000000,PUSH,SENT,2026-01-05T08:00:00+05:30,x\n" \
        + f"{phone},FAX,SENT,2026-01-05T08:00:00+05:30,x\n" + f"{phone},PUSH,SENT,2026-01-05T08:00:00,x\n" \
        + f"{phone},PUSH,SENT,2999-01-05T08:00:00+05:30,x\n" + f"{phone},PUSH\n"
    result = await service.import_prompts(db_session, pilot.id, bad)
    assert len(result.errors) == 5 and result.added == 0
    assert (await db_session.execute(select(AnalyticsPrompt))).first() is None

    dry = await service.import_prompts(db_session, pilot.id, HEADER + row, dry_run=True)
    assert dry.added == 1 and (await db_session.execute(select(AnalyticsPrompt))).first() is None
    assert (await service.import_prompts(db_session, pilot.id, "\ufeff" + HEADER + row + row)).added == 1
    assert (await service.import_prompts(db_session, pilot.id, HEADER + row)).unchanged == 1
    read = row.replace(",sent,", ",read,")
    assert (await service.import_prompts(db_session, pilot.id, HEADER + read)).upgraded == 1
    star = HEADER + "*,WHATSAPP,SENT,2026-01-05T08:00:00+05:30,group\n"
    assert (await service.import_prompts(db_session, pilot.id, star)).added == 1
    stored = (await db_session.execute(select(AnalyticsPrompt))).scalars().all()
    assert sorted((p.user_id is None, p.evidence, p.sent_at.hour, p.sent_at.minute) for p in stored) == [
        (False, "READ", 2, 30), (True, "SENT", 2, 30)]


async def test_wrong_header(db_session, pilot):
    result = await service.import_prompts(db_session, pilot.id, "phone,when\n")
    assert result.errors and "header" in result.errors[0]


async def test_attest_only_finished_days(db_session, pilot):
    today = service.ist_today()
    with pytest.raises(service.PilotError):
        await service.attest_days(db_session, pilot.id, today, today, "t")
    first, last = today - timedelta(days=3), today - timedelta(days=1)
    assert await service.attest_days(db_session, pilot.id, first, last, "t") == 3
    assert await service.attest_days(db_session, pilot.id, first, last, "t") == 0
    assert await service.unattest_days(db_session, pilot.id, last, last) == 1


async def test_cli_commands(db_session, pilot, existing_user, tmp_path, capsys):
    async def run(*argv):
        return await cli.run(cli.parser().parse_args(list(argv)), db_session)

    await service.enroll(db_session, existing_user.id, "BMSCE", "OTHER", None)
    phone = existing_user.phone_number
    assert await run("docks") == 0
    assert await run("pending") == 0
    assert phone in capsys.readouterr().out
    assert await run("verify", phone, "--test") == 0
    rider = await db_session.get(AnalyticsRider, (pilot.id, existing_user.id))
    assert rider.verification == "VERIFIED" and rider.is_test
    path = tmp_path / "p.csv"
    path.write_text(HEADER + "*,PUSH,SENT,2026-01-05T08:00:00+05:30,x\n")
    assert await run("import-prompts", str(path)) == 0
    day = str(service.ist_today() - timedelta(days=1))
    assert await run("attest", "--from", day, "--to", day, "--by", "me") == 0
    assert await run("unattest", "--from", day, "--to", day) == 0
    assert await run("close-pilot") == 0
    await db_session.commit()
    assert (await db_session.get(AnalyticsPilot, pilot.id)).is_active is False
    assert await run("pending") == 1
