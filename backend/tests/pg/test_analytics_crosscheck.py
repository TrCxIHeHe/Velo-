"""Random pilots: the SQL must agree with a separate plain-Python calculation
written from the definitions, not from the SQL."""
import random
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest

from tests.pg.analytics_world import START, PilotWorld, ist
from tests.pg.pg_support import requires_pg

pytestmark = requires_pg


def pct(n, d):
    return None if d == 0 else (Decimal(100 * n) / Decimal(d)).quantize(Decimal("0.01"), ROUND_HALF_UP)


@pytest.mark.parametrize("seed", range(8))
async def test_sql_matches_reference(pg_factory, seed):
    rng = random.Random(seed)
    w = await PilotWorld(pg_factory).setup()
    weeks = 6
    lookback = timedelta(hours=24)
    stay = rng.choice([0.4, 0.65, 0.9])

    rides = defaultdict(list)  # user -> [(start_utc, day)]
    prompts = []  # (user or None, sent_utc, delivered)
    for _ in range(25):
        user = await w.rider()
        first = rng.randrange(weeks)
        for week in range(first, weeks):
            if week > first and rng.random() > stay:
                continue
            for day in rng.sample(range(7), rng.randint(1, 3)):
                minute = rng.randrange(24 * 60)
                offset = week * 7 + day
                start = ist(offset, minute // 60, minute % 60)
                await w.ride(user, offset, start=start)
                rides[user].append((start, offset))
                if rng.random() < 0.3:
                    sent = start - timedelta(minutes=rng.choice([-30, 0, 1, 60, 1439, 1440, 1441, 3000]))
                    target = None if rng.random() < 0.05 else user
                    evidence = rng.choice(["SENT", "DELIVERED", "READ"])
                    await w.prompt(target, sent, evidence)
                    prompts.append((target, sent, evidence != "SENT"))
    attested = set(range(-1, weeks * 7))
    if seed % 2:
        attested -= set(rng.sample(sorted(attested), 6))
    for day in sorted(attested):
        await w.attest(day, day)

    as_of_days = rng.randrange(8, weeks * 7 + 2)
    as_of = START + timedelta(days=as_of_days)
    active = defaultdict(set)
    for user, rs in rides.items():
        for _, day in rs:
            active[day // 7 + 1].add(user)

    # retention
    got = {r["week_no"]: r for r in await w.query("SELECT * FROM analytics_retention(:p, :d)", d=as_of)}
    cohort = active[1]
    for n, row in got.items():
        mature = as_of_days >= 7 * n
        assert row["cohort_size"] == len(cohort)
        assert row["retained"] == len(cohort & active[n])
        assert row["retention_pct"] == (pct(len(cohort & active[n]), len(cohort)) if mature else None)

    # churn
    got = await w.query("SELECT * FROM analytics_churn(:p, :d)", d=as_of)
    assert [r["week_no"] for r in got] == list(range(1, as_of_days // 7 + 2))
    seen: set = set()
    for row in got:
        n = row["week_no"]
        prev, cur = active.get(n - 1, set()), active.get(n, set())
        new = cur - seen
        lapsed = prev - cur
        assert (row["previous_active"], row["current_active"], row["new_riders"], row["lapsed"],
                row["continuing"], row["reactivated"]) == (
            len(prev), len(cur), len(new), len(lapsed), len(prev & cur), len(cur - prev - new))
        mature = as_of_days >= 7 * n
        assert row["net_churn_pct"] == (pct(len(lapsed) - len(new), len(prev)) if mature else None)
        seen |= cur

    # unprompted
    expected = defaultdict(list)  # (rule, week) -> [(user, bucket, delivered_bucket)]
    for user, rs in rides.items():
        ordered = sorted(rs)
        first_day = min(day for _, day in ordered)
        for start, day in ordered[1:]:
            if day >= as_of_days:
                continue
            window = [p for p in prompts if p[0] in (None, user) and start - lookback <= p[1] < start]
            ist_from = (start - lookback + timedelta(minutes=330)).date()
            ist_to = (start + timedelta(minutes=330) - timedelta(microseconds=1)).date()
            covered = all((ist_from + timedelta(days=i) - START).days in attested
                          for i in range((ist_to - ist_from).days + 1))
            clean = "UNPROMPTED" if covered else "UNKNOWN"
            item = (user, "PROMPTED" if window else clean,
                    "PROMPTED" if any(p[2] for p in window) else clean)
            rules = ["ALL_REPEATS"] + (["LATER_DAY"] if day > first_day else [])
            for rule in rules:
                expected[(rule, day // 7 + 1)].append(item)
                expected[(rule, None)].append(item)
    got = {(r["repeat_rule"], r["week_no"]): r
           for r in await w.query("SELECT * FROM analytics_unprompted(:p, :d)", d=as_of)}
    assert set(got) == set(expected)
    for key, items in expected.items():
        row = got[key]
        buckets = [b for _, b, _ in items]
        unknown = buckets.count("UNKNOWN")
        riders = {u for u, _, _ in items}
        organic = {u for u, b, _ in items if b == "UNPROMPTED"}
        delivered = [b for _, _, b in items]
        assert (row["repeat_rides"], row["prompted"], row["unprompted"], row["unknown"]) == (
            len(items), buckets.count("PROMPTED"), buckets.count("UNPROMPTED"), unknown)
        assert row["unprompted_ride_pct"] == (None if unknown else pct(buckets.count("UNPROMPTED"), len(items)))
        assert row["unprompted_rider_pct"] == (None if unknown else pct(len(organic), len(riders)))
        assert row["delivered_only_unprompted_pct"] == (
            None if "UNKNOWN" in delivered else pct(delivered.count("UNPROMPTED"), len(items)))
