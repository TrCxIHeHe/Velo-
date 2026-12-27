"""Metric definitions against hand-computed answers (PostgreSQL)."""
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest

from tests.pg.analytics_world import START, PilotWorld, ist
from tests.pg.pg_support import requires_pg

pytestmark = requires_pg


def d(value) -> Decimal:
    return Decimal(value)


@pytest.fixture
async def w(pg_factory):
    return await PilotWorld(pg_factory).setup()


async def retention(w, days_after_start):
    rows = await w.query("SELECT * FROM analytics_retention(:p, :d)",
                         d=START + timedelta(days=days_after_start))
    return {r["week_no"]: r for r in rows}


async def churn(w, days_after_start):
    rows = await w.query("SELECT * FROM analytics_churn(:p, :d)", d=START + timedelta(days=days_after_start))
    return {r["week_no"]: r for r in rows}


async def unprompted(w, rule="LATER_DAY", week=None, as_of=60):
    rows = await w.query("SELECT * FROM analytics_unprompted(:p, :d)", d=START + timedelta(days=as_of))
    found = [r for r in rows if r["repeat_rule"] == rule and r["week_no"] == week]
    return found[0] if found else None


async def test_retention_60_40_30_and_maturity(w):
    riders = [await w.rider() for _ in range(10)]
    for i, r in enumerate(riders):
        await w.ride(r, 0)
        await w.ride(r, 1)  # a second Week 1 ride must not count twice
        if i < 6:
            await w.ride(r, 7)
        if i < 4:
            await w.ride(r, 14)
        if i < 3:
            await w.ride(r, 21)
    late_joiner = await w.rider()
    await w.ride(late_joiner, 8)  # not in the Week 1 cohort

    got = await retention(w, 28)
    assert [(n, got[n]["retained"], got[n]["retention_pct"]) for n in (1, 2, 3, 4)] == [
        (1, 10, d("100.00")), (2, 6, d("60.00")), (3, 4, d("40.00")), (4, 3, d("30.00"))]
    assert all(got[n]["cohort_size"] == 10 and got[n]["status"] == "OK" for n in (1, 2, 3, 4))

    early = await retention(w, 27)  # Week 4's last day is still running
    assert early[3]["retention_pct"] == d("40.00")
    assert early[4]["retention_pct"] is None and early[4]["status"] == "NOT_YET_MEASURABLE"


async def test_retention_without_cohort_is_not_zero(w):
    got = await retention(w, 28)
    assert got[2]["retention_pct"] is None and got[2]["status"] == "NO_COHORT"


async def test_retention_week_cut_short_by_end_date_is_not_measurable(pg_factory):
    w = await PilotWorld(pg_factory).setup(end_date=START + timedelta(days=10))
    r = await w.rider()
    await w.ride(r, 0)
    got = await retention(w, 40)
    assert got[1]["status"] == "OK" and got[2]["status"] == "NOT_YET_MEASURABLE"


async def test_churn_bridge(w):
    old = [await w.rider() for _ in range(11)]
    comeback = old.pop()
    await w.ride(comeback, 0)  # week 1 only
    for r in old:  # 10 riders active in week 2
        await w.ride(r, 7)
    for r in old[:7]:
        await w.ride(r, 14)
    for _ in range(2):
        await w.ride(await w.rider(), 14)
    await w.ride(comeback, 14)

    week3 = (await churn(w, 21))[3]
    assert {k: week3[k] for k in ("previous_active", "continuing", "new_riders", "reactivated", "lapsed",
                                  "current_active", "net_new_riders")} == {
        "previous_active": 10, "continuing": 7, "new_riders": 2, "reactivated": 1, "lapsed": 3,
        "current_active": 10, "net_new_riders": -1}
    assert week3["net_churn_pct"] == d("10.00") and week3["gross_lapse_pct"] == d("30.00")
    running = (await churn(w, 20))[3]
    assert running["net_churn_pct"] is None and running["status"] == "NOT_YET_MEASURABLE"
    assert (await churn(w, 21))[1]["status"] == "NO_PREVIOUS_RIDERS"


async def test_negative_net_churn(w):
    first = await w.rider()
    await w.ride(first, 0)
    await w.ride(first, 7)
    await w.ride(await w.rider(), 7)
    week2 = (await churn(w, 14))[2]
    assert week2["net_churn_pct"] == d("-100.00") and week2["net_new_riders"] == 1


async def test_unprompted_share_62_5(w):
    riders = [await w.rider() for _ in range(8)]
    for r in riders:
        await w.ride(r, 0)
        await w.ride(r, 3)
    for r in riders[:3]:
        await w.prompt(r, ist(3, 8))
    await w.prompt(riders[4], ist(3, 9))       # exactly at ride start: not a prompt
    await w.prompt(riders[5], ist(3, 9, 1))    # after ride start: not a prompt
    await w.prompt(riders[6], ist(2, 8, 59))   # 24h01m before: outside lookback
    await w.attest(0, 3)

    got = await unprompted(w)
    assert (got["repeat_rides"], got["prompted"], got["unprompted"], got["unknown"]) == (8, 3, 5, 0)
    assert got["unprompted_ride_pct"] == d("62.50") and got["unprompted_rider_pct"] == d("62.50")
    # nothing was confirmed delivered, so the delivered-only view sees no prompts
    assert got["delivered_only_unprompted_pct"] == d("100.00")
    assert await unprompted(w, week=1) == {**got, "week_no": 1}


async def test_lookback_start_is_inclusive_and_broadcast_reaches_everyone(w):
    a, b = await w.rider(), await w.rider()
    for r in (a, b):
        await w.ride(r, 0)
        await w.ride(r, 3)
    await w.prompt(None, ist(2, 9))  # broadcast exactly 24h before
    await w.attest(0, 3)
    assert (await unprompted(w))["prompted"] == 2


async def test_missing_attestation_withholds_the_share(w):
    a, b = await w.rider(), await w.rider()
    for r in (a, b):
        await w.ride(r, 0)
    await w.ride(a, 3)
    await w.ride(b, 5)
    await w.prompt(a, ist(3, 8))
    await w.attest(4, 4)  # b's lookback also touches day 5
    got = await unprompted(w)
    assert (got["prompted"], got["unprompted"], got["unknown"]) == (1, 0, 1)
    assert got["unprompted_ride_pct"] is None and got["status"] == "INCOMPLETE_PROMPT_LOG"
    await w.attest(5, 5)
    assert (await unprompted(w))["unprompted_ride_pct"] == d("50.00")


async def test_todays_rides_do_not_blank_the_share(w):
    r = await w.rider()
    await w.ride(r, 0)
    await w.ride(r, 3)
    await w.ride(r, 4)  # "today": cannot be attested yet
    await w.attest(0, 3)
    live = await unprompted(w, as_of=4)
    assert (live["repeat_rides"], live["unknown"], live["unprompted_ride_pct"]) == (1, 0, d("100.00"))


async def test_code_of_a_rejected_or_test_referrer_does_not_count(w):
    for referrer in (await w.rider(campus="OTHER", verification="REJECTED"),
                     await w.rider(campus="OTHER", is_test=True)):
        await w.rider(source="PEER_REFERRAL", referrer=referrer)
    (total,) = [r for r in await w.query("SELECT * FROM analytics_referral(:p)") if r["week_no"] is None]
    assert (total["verified_signups"], total["via_referral_code"], total["via_other"]) == (2, 0, 2)


async def test_return_leg_on_first_day_is_not_a_headline_repeat(w):
    r = await w.rider()
    await w.ride(r, 0, 9)
    await w.ride(r, 0, 17, origin=w.b, end=w.a)
    await w.attest(-1, 0)
    assert await unprompted(w) is None
    assert (await unprompted(w, "ALL_REPEATS"))["repeat_rides"] == 1


async def test_week_boundary_is_ist_midnight(w):
    r = await w.rider()
    await w.ride(r, 0, start=ist(6, 23, 59, 59))
    await w.ride(r, 0, start=ist(7, 0))
    rows = await w.query("SELECT week_no FROM analytics_eligible_rides(:p) ORDER BY started_at")
    assert [x["week_no"] for x in rows] == [1, 2]


async def test_only_real_eligible_rides_count(w):
    good = await w.rider()
    await w.ride(good, 0)
    await w.ride(good, 1, origin=w.b, end=w.a)
    await w.ride(good, 2, source="SIMULATED")
    await w.ride(good, 2, source="LEGACY")
    await w.ride(good, 2, end=w.other)
    await w.ride(good, -1)  # before the pilot
    for bad in (await w.rider(verification="PENDING"), await w.rider(verification="REJECTED"),
                await w.rider(is_test=True), await w.rider(role="ADMIN"), await w.user()):
        await w.ride(bad, 0)
    await w.ride(await w.rider(), 0, status="ACTIVE")
    rows = await w.query("SELECT user_id FROM analytics_eligible_rides(:p)")
    assert [x["user_id"] for x in rows] == [good, good]
    quality = {x["check_name"]: x["value"] for x in
               await w.query("SELECT * FROM analytics_quality(:p, :d)", d=START + timedelta(days=7))}
    assert quality["eligible_rides"] == 2
    assert quality["route_rides_not_hardware"] == 2
    assert quality["riders_on_route_not_enrolled"] == 1
    assert quality["riders_awaiting_verification"] == 1
    assert quality["route_rides_still_active"] == 1
    assert quality["past_days_without_prompt_attestation"] == 7


async def test_referral_30_and_20(w):
    seed = await w.rider(campus="OTHER")
    for _ in range(4):
        await w.rider(source="PEER_REFERRAL", referrer=seed)
    for _ in range(2):
        await w.rider(source="DOCK_OBSERVED")
    for _ in range(13):
        await w.rider(source="CAMPUS_EVENT")
    await w.rider(source="PAID_AD", signed_up=ist(2))
    await w.rider(source="DOCK_OBSERVED", verification="PENDING")
    await w.rider(source="DOCK_OBSERVED", is_test=True)
    await w.rider(source="DOCK_OBSERVED", signed_up=ist(-30))  # before signups opened
    rows = {r["week_no"]: r for r in await w.query("SELECT * FROM analytics_referral(:p)")}
    total = rows[None]
    assert (total["verified_signups"], total["via_referral_code"], total["via_dock_observed"],
            total["via_paid_ad"], total["via_other"]) == (20, 4, 2, 1, 13)
    assert total["organic_peer_pct"] == d("30.00") and total["code_referral_pct"] == d("20.00")
    assert rows[0]["verified_signups"] == 19 and rows[1]["verified_signups"] == 1


async def test_referral_without_signups_is_null(w):
    (total,) = await w.query("SELECT * FROM analytics_referral(:p)")
    assert total["verified_signups"] == 0 and total["organic_peer_pct"] is None


async def test_views_run_and_reader_role_sees_only_views(w):
    await w.ride(await w.rider(), 0)
    for name in ("retention", "churn", "unprompted", "referral", "quality"):
        await w.query(f"SELECT * FROM v_analytics_{name} WHERE pilot_id = :p")
    import asyncpg

    from tests.pg.pg_support import PG_URL
    role = f"mb_test_{uuid.uuid4().hex[:10]}"
    script = (await _read_script()).replace(":'pw'", "'reader-test-password'")
    script = script.replace("metabase_reader", role)
    admin = await asyncpg.connect(PG_URL.replace("+asyncpg", ""))
    try:
        await admin.execute(script)
        async with admin.transaction():
            await admin.execute(f"SET LOCAL ROLE {role}")
            for name in ("retention", "churn", "unprompted", "referral", "quality"):
                await admin.fetch(f"SELECT * FROM v_analytics_{name}")
        for table in ("users", "rides", "analytics_riders"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                async with admin.transaction():
                    await admin.execute(f"SET LOCAL ROLE {role}")
                    await admin.fetch(f"SELECT * FROM {table}")
    finally:
        await admin.execute(f"DROP OWNED BY {role}; DROP ROLE {role}")
        await admin.close()


async def _read_script() -> str:
    from tests.pg.pg_support import BACKEND_DIR
    return (BACKEND_DIR / "docker" / "metabase_readonly.sql").read_text()
