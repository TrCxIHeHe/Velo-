"""Capture logic shared by the rider API and the operator CLI."""
import csv
import hashlib
import io
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.repository import AuditLogRepository
from app.core.exceptions import AppException
from app.core.timeutil import naive_utcnow, to_naive_utc
from app.models.analytics import (
    CAMPUSES,
    CHANNELS,
    EVIDENCE,
    SOURCES,
    AnalyticsAttestedDay,
    AnalyticsPilot,
    AnalyticsPrompt,
    AnalyticsRider,
)
from app.models.dock import Dock
from app.models.user import User

IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L
CSV_COLUMNS = ["phone", "channel", "evidence", "sent_at", "campaign"]
MAX_CSV_ROWS = 5000


class PilotError(AppException):
    def __init__(self, code: str, message: str, http_status: int = 422):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def ist_today() -> date:
    return datetime.now(IST).date()


async def active_pilot(session: AsyncSession) -> AnalyticsPilot | None:
    """The active pilot, only while signups are open."""
    pilot = (
        await session.execute(select(AnalyticsPilot).where(AnalyticsPilot.is_active.is_(True)))
    ).scalar_one_or_none()
    if pilot is None:
        return None
    today = ist_today()
    if today < pilot.signup_open_date or (pilot.end_date and today > pilot.end_date):
        return None
    return pilot


async def get_rider(session: AsyncSession, pilot_id: uuid.UUID, user_id: uuid.UUID) -> AnalyticsRider | None:
    return await session.get(AnalyticsRider, (pilot_id, user_id))


async def enroll(
    session: AsyncSession, user_id: uuid.UUID, campus: str, source: str, referral_code: str | None
) -> AnalyticsRider:
    """Record campus and first-touch source once. There is no update path."""
    pilot = await active_pilot(session)
    if pilot is None:
        raise PilotError("PILOT_NOT_ACTIVE", "No pilot is open for signups.", 404)
    if campus not in CAMPUSES or source not in SOURCES:
        raise PilotError("PILOT_INVALID_CHOICE", "Unknown campus or source.")
    if await get_rider(session, pilot.id, user_id):
        raise PilotError("PILOT_ALREADY_ENROLLED", "You have already answered.", 409)

    code = (referral_code or "").strip().upper()
    referrer = None
    if source == "PEER_REFERRAL":
        found = (
            await session.execute(
                select(AnalyticsRider).where(
                    AnalyticsRider.pilot_id == pilot.id, AnalyticsRider.referral_code == code
                )
            )
        ).scalar_one_or_none()
        if found is None or found.user_id == user_id:
            raise PilotError("PILOT_INVALID_REFERRAL", "That referral code is not valid.")
        referrer = found.user_id
    elif code:
        raise PilotError("PILOT_INVALID_REFERRAL", "A code applies only to a classmate referral.")

    while True:
        own = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
        clash = await session.execute(select(AnalyticsRider).where(AnalyticsRider.referral_code == own))
        if clash.first() is None:
            break
    rider = AnalyticsRider(
        pilot_id=pilot.id, user_id=user_id, campus=campus, source=source,
        referred_by=referrer, referral_code=own,
    )
    session.add(rider)
    try:
        await session.flush()
    except IntegrityError as exc:  # double submit
        raise PilotError("PILOT_ALREADY_ENROLLED", "You have already answered.", 409) from exc
    return rider


# ── operator actions ─────────────────────────────────────────────────────


async def create_pilot(
    session: AsyncSession, *, name: str, dock_a: uuid.UUID, dock_b: uuid.UUID, start: date,
    end: date | None = None, signup_open: date | None = None, lookback_hours: int = 24,
) -> AnalyticsPilot:
    if dock_a == dock_b:
        raise PilotError("PILOT_BAD_DOCKS", "The two docks must be different.")
    for dock_id in (dock_a, dock_b):
        dock = await session.get(Dock, dock_id)
        if dock is None or not dock.is_active or dock.is_demo:
            raise PilotError("PILOT_BAD_DOCKS", f"Dock {dock_id} must exist, be active and not be a demo dock.")
    signup_open = signup_open or start
    if signup_open > start or (end and end < start):
        raise PilotError("PILOT_BAD_DATES", "Need signup_open <= start <= end.")
    if not 1 <= lookback_hours <= 168:
        raise PilotError("PILOT_BAD_LOOKBACK", "Lookback must be 1 to 168 hours.")
    open_pilot = await session.execute(select(AnalyticsPilot).where(AnalyticsPilot.is_active.is_(True)))
    if open_pilot.first():
        raise PilotError("PILOT_EXISTS", "Close the active pilot first.", 409)
    pilot = AnalyticsPilot(
        name=name, dock_a_id=dock_a, dock_b_id=dock_b, start_date=start, end_date=end,
        signup_open_date=signup_open, lookback_hours=lookback_hours,
    )
    session.add(pilot)
    await session.flush()
    await AuditLogRepository(session).log(None, "PILOT_CREATED", "analytics_pilot", str(pilot.id))
    return pilot


async def user_by_phone(session: AsyncSession, phone: str) -> User | None:
    return (
        await session.execute(select(User).where(User.phone_number == phone.replace(" ", "")))
    ).scalar_one_or_none()


async def set_verification(
    session: AsyncSession, pilot_id: uuid.UUID, phone: str, status: str, is_test: bool
) -> None:
    user = await user_by_phone(session, phone)
    rider = await get_rider(session, pilot_id, user.id) if user else None
    if rider is None:
        raise PilotError("PILOT_RIDER_UNKNOWN", f"No enrolled rider with phone {phone}.", 404)
    rider.verification = status
    rider.is_test = is_test
    await AuditLogRepository(session).log(
        None, "PILOT_RIDER_VERIFIED", "user", str(user.id), meta=f"status={status} is_test={is_test}"
    )
    await session.flush()


@dataclass
class ImportResult:
    added: int = 0
    upgraded: int = 0
    unchanged: int = 0
    errors: list[str] = field(default_factory=list)


async def import_prompts(
    session: AsyncSession, pilot_id: uuid.UUID, csv_text: str, *, dry_run: bool = False
) -> ImportResult:
    """All or nothing: any bad row means nothing is written.

    ``phone`` is a rider's number, or ``*`` for a broadcast to everyone.
    ``sent_at`` is ISO 8601 with an offset, e.g. 2027-01-11T08:00:00+05:30.
    Importing the same message again with stronger evidence upgrades it.
    """
    result = ImportResult()
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if [c.strip() for c in reader.fieldnames or []] != CSV_COLUMNS:
        result.errors.append("header must be exactly: " + ",".join(CSV_COLUMNS))
        return result

    parsed: dict[str, dict] = {}
    for line, raw in enumerate(reader, start=2):
        if line - 1 > MAX_CSV_ROWS:
            result.errors.append(f"more than {MAX_CSV_ROWS} rows; split the file")
            break
        if None in raw or any(v is None for v in raw.values()):
            result.errors.append(f"line {line}: wrong number of columns")
            continue
        row = {k.strip(): v.strip() for k, v in raw.items()}
        channel, evidence = row["channel"].upper(), row["evidence"].upper()
        user_id = None
        if row["phone"] != "*":
            user = await user_by_phone(session, row["phone"])
            if user is None:
                result.errors.append(f"line {line}: no account with that phone number")
                continue
            user_id = user.id
        if channel not in CHANNELS:
            result.errors.append(f"line {line}: channel must be one of {', '.join(CHANNELS)}")
            continue
        if evidence not in EVIDENCE:
            result.errors.append(f"line {line}: evidence must be one of {', '.join(EVIDENCE)}")
            continue
        if not row["campaign"] or len(row["campaign"]) > 100:
            result.errors.append(f"line {line}: campaign must be 1 to 100 characters")
            continue
        try:
            sent = datetime.fromisoformat(row["sent_at"])
        except ValueError:
            result.errors.append(f"line {line}: sent_at is not ISO 8601")
            continue
        if sent.tzinfo is None:
            result.errors.append(f"line {line}: sent_at needs an offset such as +05:30")
            continue
        sent_utc = to_naive_utc(sent)
        if sent_utc > naive_utcnow():
            result.errors.append(f"line {line}: sent_at is in the future")
            continue
        key = hashlib.sha256(
            f"{user_id or '*'}|{channel}|{sent_utc.isoformat()}|{row['campaign']}".encode()
        ).hexdigest()
        previous = parsed.get(key)
        if previous and EVIDENCE.index(previous["evidence"]) >= EVIDENCE.index(evidence):
            continue
        parsed[key] = {"user_id": user_id, "channel": channel, "evidence": evidence,
                       "campaign": row["campaign"], "sent_at": sent_utc}

    if result.errors:
        return result
    for key, values in parsed.items():
        existing = (
            await session.execute(
                select(AnalyticsPrompt).where(
                    AnalyticsPrompt.pilot_id == pilot_id, AnalyticsPrompt.dedupe_key == key
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            result.added += 1
            if not dry_run:
                session.add(AnalyticsPrompt(pilot_id=pilot_id, dedupe_key=key, **values))
        elif EVIDENCE.index(values["evidence"]) > EVIDENCE.index(existing.evidence):
            result.upgraded += 1
            if not dry_run:
                existing.evidence = values["evidence"]
        else:
            result.unchanged += 1
    await session.flush()
    return result


async def attest_days(session: AsyncSession, pilot_id: uuid.UUID, first: date, last: date, by: str) -> int:
    """Confirm the prompt log is complete for finished IST days."""
    if last < first:
        raise PilotError("PILOT_BAD_DATES", "The range is backwards.")
    if last >= ist_today():
        raise PilotError("PILOT_BAD_DATES", "Only days that have ended can be attested.")
    added = 0
    day = first
    while day <= last:
        if await session.get(AnalyticsAttestedDay, (pilot_id, day)) is None:
            session.add(AnalyticsAttestedDay(pilot_id=pilot_id, local_date=day, attested_by=by))
            added += 1
        day += timedelta(days=1)
    await session.flush()
    await AuditLogRepository(session).log(
        None, "PILOT_DAYS_ATTESTED", "analytics_pilot", str(pilot_id), meta=f"{first}..{last} by={by}"
    )
    return added


async def unattest_days(session: AsyncSession, pilot_id: uuid.UUID, first: date, last: date) -> int:
    result = await session.execute(
        delete(AnalyticsAttestedDay).where(
            AnalyticsAttestedDay.pilot_id == pilot_id,
            AnalyticsAttestedDay.local_date >= first,
            AnalyticsAttestedDay.local_date <= last,
        )
    )
    await AuditLogRepository(session).log(
        None, "PILOT_DAYS_UNATTESTED", "analytics_pilot", str(pilot_id), meta=f"{first}..{last}"
    )
    return result.rowcount
