"""Builds pilot data directly, with times written in IST."""
import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import text

from app.analytics.service import IST
from app.core.timeutil import to_naive_utc
from app.models import (
    AnalyticsAttestedDay,
    AnalyticsPilot,
    AnalyticsPrompt,
    AnalyticsRider,
    Dock,
    Ride,
    User,
)

START = date(2027, 1, 11)


def ist(day: int, hour: int = 9, minute: int = 0, second: int = 0) -> datetime:
    """Naive UTC for an IST wall-clock time, ``day`` days after pilot start."""
    local = datetime(START.year, START.month, START.day, hour, minute, second, tzinfo=IST)
    return to_naive_utc(local + timedelta(days=day))


class PilotWorld:
    def __init__(self, factory):
        self.factory = factory
        self._n = 0

    async def add(self, *rows):
        async with self.factory() as s:
            s.add_all(rows)
            await s.commit()

    async def dock(self, demo=False) -> uuid.UUID:
        dock = Dock(id=uuid.uuid4(), name=f"D{uuid.uuid4().hex[:6]}", location_lat=12.9,
                    location_lng=77.5, total_slots=4, is_demo=demo)
        await self.add(dock)
        return dock.id

    async def setup(self, **pilot):
        self.a, self.b, self.other = await self.dock(), await self.dock(), await self.dock()
        values = {"name": "Pilot", "dock_a_id": self.a, "dock_b_id": self.b, "start_date": START,
                  "signup_open_date": START - timedelta(days=14), "lookback_hours": 24}
        values.update(pilot)
        self.pilot = uuid.uuid4()
        await self.add(AnalyticsPilot(id=self.pilot, **values))
        return self

    async def user(self, *, signed_up=None, role="USER") -> uuid.UUID:
        self._n += 1
        user = User(id=uuid.uuid4(), firebase_uid=f"fb{uuid.uuid4()}", phone_number=f"+9190000{self._n:05d}",
                    role=role, created_at=signed_up or ist(-7))
        await self.add(user)
        return user.id

    async def rider(self, *, campus="BMSCE", source="OTHER", referrer=None, verification="VERIFIED",
                    is_test=False, signed_up=None, role="USER", captured=None) -> uuid.UUID:
        uid = await self.user(signed_up=signed_up, role=role)
        await self.add(AnalyticsRider(
            pilot_id=self.pilot, user_id=uid, campus=campus, source=source, referred_by=referrer,
            referral_code=uuid.uuid4().hex[:8], verification=verification, is_test=is_test,
            captured_at=captured or ist(-7)))
        return uid

    async def ride(self, user, day, hour=9, *, start=None, origin=None, end=None,
                   source="HARDWARE", status="COMPLETED") -> uuid.UUID:
        started = start or ist(day, hour)
        done = status == "COMPLETED"
        ride = Ride(id=uuid.uuid4(), user_id=user, start_dock_id=origin or self.a,
                    end_dock_id=(end or self.b) if done else None, status=status,
                    started_at=started, ended_at=started + timedelta(minutes=10) if done else None,
                    activation_source=source)
        await self.add(ride)
        return ride.id

    async def prompt(self, user, sent_at, evidence="SENT", channel="WHATSAPP"):
        await self.add(AnalyticsPrompt(pilot_id=self.pilot, user_id=user, channel=channel,
                                       evidence=evidence, campaign="c", sent_at=sent_at,
                                       dedupe_key=uuid.uuid4().hex))

    async def attest(self, first_day, last_day):
        await self.add(*[AnalyticsAttestedDay(pilot_id=self.pilot, local_date=START + timedelta(days=d),
                                              attested_by="t") for d in range(first_day, last_day + 1)])

    async def query(self, sql, **params) -> list[dict]:
        async with self.factory() as s:
            found = await s.execute(text(sql), {"p": self.pilot, **params})
            return [dict(r) for r in found.mappings()]
