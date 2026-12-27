"""Run the pilot analytics end to end on MADE-UP data.

    DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/velo_demo \
        python scripts/pilot_demo.py

The database name must end in "_demo": its contents are erased on every run.
Rides are inserted directly; no dock or scooter is involved.
"""
import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
URL = os.environ.get("DATABASE_URL", "")
if not URL.split("?")[0].endswith("_demo") or os.environ.get("ENVIRONMENT") in ("production", "staging"):
    sys.exit('Refusing to run: set DATABASE_URL to a throwaway database whose name ends in "_demo".')
sys.path.insert(0, str(BACKEND))

from alembic.config import Config  # noqa: E402
from sqlalchemy import text  # noqa: E402

from alembic import command  # noqa: E402
from app.analytics import cli, service  # noqa: E402
from app.core.timeutil import to_naive_utc  # noqa: E402
from app.database import AsyncSessionFactory, engine  # noqa: E402
from app.models import Dock, Ride, User  # noqa: E402

TODAY = service.ist_today()
START = TODAY - timedelta(days=35)  # four full weeks are already over


def at(day: int, hour: int) -> datetime:
    local = datetime(START.year, START.month, START.day, hour, tzinfo=service.IST)
    return local + timedelta(days=day)


async def reset() -> None:
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await engine.dispose()


def migrate() -> None:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.attributes["database_url"] = URL
    command.upgrade(cfg, "head")


async def seed() -> None:
    engine.echo = False
    async with AsyncSessionFactory() as s:
        a, b = (Dock(id=uuid.uuid4(), name=n, location_lat=12.9, location_lng=77.5, total_slots=4)
                for n in ("Demo Metro", "Demo BMSCE"))
        s.add_all([a, b])
        await s.flush()
        pilot = await service.create_pilot(s, name="DEMO", dock_a=a.id, dock_b=b.id, start=START,
                                           signup_open=START - timedelta(days=7))

        # 10 riders: 3 came by classmate code, 2 saw the dock, 3 heard from a friend, 2 saw an ad.
        sources = ["OTHER"] * 3 + ["PEER_REFERRAL"] * 3 + ["DOCK_OBSERVED"] * 2 + ["PAID_AD"] * 2
        riders, phones, code = [], [], None
        for i, source in enumerate(sources):
            signed_up = to_naive_utc(at(-1, 10))
            user = User(id=uuid.uuid4(), firebase_uid=f"demo-{i}", phone_number=f"+9100000000{i:02d}",
                        role="USER", created_at=signed_up)
            s.add(user)
            await s.flush()
            rider = await service.enroll(s, user.id, "BMSCE", source,
                                         code if source == "PEER_REFERRAL" else None)
            rider.captured_at = signed_up
            code = code or rider.referral_code
            await service.set_verification(s, pilot.id, user.phone_number, "VERIFIED", False)
            riders.append(user.id)
            phones.append(user.phone_number)

        # Week 1: all 10 ride. Week 2: 6 return. Week 3: 4. Week 4: 3.
        for week, count in enumerate((10, 6, 4, 3)):
            for user_id in riders[:count]:
                started = to_naive_utc(at(week * 7, 9))
                s.add(Ride(id=uuid.uuid4(), user_id=user_id, start_dock_id=a.id, end_dock_id=b.id,
                           status="COMPLETED", started_at=started,
                           ended_at=started + timedelta(minutes=8), activation_source="HARDWARE"))
        await s.flush()

        # Five riders get a WhatsApp reminder two hours before their week 2 ride.
        lines = [",".join(service.CSV_COLUMNS)]
        lines += [f"{p},WHATSAPP,SENT,{at(7, 7).isoformat()},demo-nudge" for p in phones[:5]]
        result = await service.import_prompts(s, pilot.id, "\n".join(lines))
        assert not result.errors, result.errors
        await service.attest_days(s, pilot.id, START - timedelta(days=1),
                                  TODAY - timedelta(days=1), "demo")
        pilot.end_date = START + timedelta(days=27)  # a four-week pilot
        await s.commit()


async def report() -> None:
    print("MADE-UP DATA. This is not a pilot result.")
    print("Expect: retention 60 / 40 / 30, unprompted rides 8 of 13, referral 3 code + 2 dock of 10.")
    await cli.main(["report"])


async def run() -> None:
    await seed()
    await report()


if __name__ == "__main__":
    asyncio.run(reset())
    migrate()
    asyncio.run(run())
