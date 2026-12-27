"""Pilot operator commands. Run inside the backend container:

    python -m app.analytics.cli <command> --help
"""
import argparse
import asyncio
import sys
import uuid
from datetime import date
from pathlib import Path

from sqlalchemy import select, text

from app.analytics import service
from app.database import AsyncSessionFactory, engine
from app.models.analytics import AnalyticsPilot, AnalyticsRider
from app.models.dock import Dock
from app.models.user import User

REPORT_VIEWS = ("quality", "retention", "churn", "unprompted", "referral")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.analytics.cli")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("docks", help="list docks and their ids")
    c = sub.add_parser("create-pilot")
    c.add_argument("--name", required=True)
    c.add_argument("--dock-a", type=uuid.UUID, required=True)
    c.add_argument("--dock-b", type=uuid.UUID, required=True)
    c.add_argument("--start", type=date.fromisoformat, required=True)
    c.add_argument("--end", type=date.fromisoformat)
    c.add_argument("--signup-open", type=date.fromisoformat)
    c.add_argument("--lookback-hours", type=int, default=24)
    sub.add_parser("close-pilot")
    sub.add_parser("pending", help="riders awaiting verification")
    v = sub.add_parser("verify")
    v.add_argument("phone", help="E.164, e.g. +919876543210")
    v.add_argument("--reject", action="store_true")
    v.add_argument("--test", action="store_true", help="team or test account: never counted")
    i = sub.add_parser("import-prompts")
    i.add_argument("csv_file", type=Path)
    i.add_argument("--dry-run", action="store_true")
    for name in ("attest", "unattest"):
        a = sub.add_parser(name)
        a.add_argument("--from", dest="first", type=date.fromisoformat, required=True)
        a.add_argument("--to", dest="last", type=date.fromisoformat, required=True)
        if name == "attest":
            a.add_argument("--by", required=True, help="your name")
    sub.add_parser("report", help="print every metric for the active pilot")
    return p


async def run(args, session) -> int:
    if args.command == "docks":
        for d in (await session.execute(select(Dock).order_by(Dock.name))).scalars():
            print(f"{d.id}  {d.name}  active={d.is_active} demo={d.is_demo}")
        return 0
    if args.command == "create-pilot":
        pilot = await service.create_pilot(
            session, name=args.name, dock_a=args.dock_a, dock_b=args.dock_b, start=args.start,
            end=args.end, signup_open=args.signup_open, lookback_hours=args.lookback_hours,
        )
        print(f"created pilot {pilot.id}")
        return 0

    pilot = (
        await session.execute(select(AnalyticsPilot).where(AnalyticsPilot.is_active.is_(True)))
    ).scalar_one_or_none()
    if pilot is None:
        print("no active pilot", file=sys.stderr)
        return 1

    if args.command == "close-pilot":
        pilot.is_active = False
        print("pilot closed")
    elif args.command == "pending":
        query = (
            select(User.phone_number, User.name, AnalyticsRider.campus, AnalyticsRider.source)
            .join(AnalyticsRider, AnalyticsRider.user_id == User.id)
            .where(AnalyticsRider.pilot_id == pilot.id, AnalyticsRider.verification == "PENDING")
        )
        for row in await session.execute(query):
            print(*row, sep="  ")
    elif args.command == "verify":
        status = "REJECTED" if args.reject else "VERIFIED"
        await service.set_verification(session, pilot.id, args.phone, status, args.test)
        print(f"{status} test={args.test}")
    elif args.command == "import-prompts":
        result = await service.import_prompts(
            session, pilot.id, args.csv_file.read_text(encoding="utf-8"), dry_run=args.dry_run
        )
        if result.errors:
            print("nothing imported:", *result.errors, sep="\n  ", file=sys.stderr)
            return 1
        label = "would add" if args.dry_run else "added"
        print(f"{label}={result.added} upgraded={result.upgraded} unchanged={result.unchanged}")
    elif args.command == "attest":
        print(f"attested {await service.attest_days(session, pilot.id, args.first, args.last, args.by)} day(s)")
    elif args.command == "unattest":
        print(f"removed {await service.unattest_days(session, pilot.id, args.first, args.last)} day(s)")
    elif args.command == "report":
        for name in REPORT_VIEWS:
            found = await session.execute(
                text(f"SELECT * FROM v_analytics_{name} WHERE pilot_id = :p"), {"p": pilot.id}
            )
            print(f"\n== {name} ==")
            names = list(found.keys())  # Result is not a mapping
            columns = [c for c in names if c not in ("pilot_id", "pilot_name", "is_active")]
            print(" | ".join(columns))
            for row in found.mappings():
                print(" | ".join("-" if row[c] is None else str(row[c]) for c in columns))
    return 0


async def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    engine.echo = False
    try:
        async with AsyncSessionFactory() as session:
            try:
                code = await run(args, session)
                await (session.commit() if code == 0 else session.rollback())
                return code
            except service.PilotError as exc:
                await session.rollback()
                print(f"{exc.code}: {exc.message}", file=sys.stderr)
                return 1
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
