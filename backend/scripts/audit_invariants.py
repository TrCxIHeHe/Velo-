"""Read-only invariant audit (Stage 1). Safe in every environment.

Mirrors the pre-flight checks of migrations 20261212_0002/_0003 and adds
runtime consistency checks the database cannot express as constraints.

    python scripts/audit_invariants.py
    python scripts/audit_invariants.py --database-url postgresql+asyncpg://... --json out.json

Runs in one READ ONLY transaction. Prints a summary; exit code 0 when every
check is clean, 1 when any finding exists. Never repairs anything.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

ACTIVATION_STATE = (
    "(status = 'PENDING' AND activation_source IS NULL AND started_at IS NULL)"
    " OR (status IN ('ACTIVE', 'COMPLETED') AND activation_source IS NOT NULL AND started_at IS NOT NULL)"
    " OR (status IN ('CANCELLED', 'EXPIRED') AND ((started_at IS NULL AND activation_source IS NULL)"
    " OR (started_at IS NOT NULL AND activation_source IS NOT NULL)))"
)

# name -> query returning the offending rows (empty = clean)
CHECKS: dict[str, str] = {
    # ── constraints (mirrors of migration CHECK/UNIQUE) ──
    "ride_status_invalid":
        "SELECT id, status FROM rides WHERE status NOT IN ('PENDING','ACTIVE','COMPLETED','CANCELLED','EXPIRED')",
    "ride_activation_state_inconsistent":
        f"SELECT id, status, activation_source, started_at FROM rides WHERE NOT ({ACTIVATION_STATE})",
    "vehicle_status_invalid":
        "SELECT id, status FROM vehicles WHERE status NOT IN ('AVAILABLE','IN_RIDE','MAINTENANCE')",
    "vehicle_battery_out_of_range":
        "SELECT id, battery_level FROM vehicles WHERE battery_level < 0 OR battery_level > 100",
    "duplicate_slot_number":
        "SELECT dock_id, slot_number, count(*) AS n FROM dock_slots GROUP BY dock_id, slot_number HAVING count(*) > 1",
    "ledger_amount_not_positive":
        "SELECT id, amount_paise FROM wallet_transactions WHERE amount_paise <= 0",
    "ledger_source_fund_violation":
        "SELECT id, source, fund_type FROM wallet_transactions WHERE "
        "(source IN ('SIMULATED_TOPUP','LEGACY_OPENING_BALANCE','LEGACY_TOPUP') AND fund_type <> 'SIMULATED') "
        "OR (source = 'TOPUP' AND fund_type <> 'REAL')",
    "negative_fund_balance":
        "SELECT id, real_balance_paise, simulated_balance_paise FROM wallets "
        "WHERE real_balance_paise < 0 OR simulated_balance_paise < 0",
    # ── runtime consistency ──
    "fund_balance_differs_from_ledger":
        "SELECT w.id, w.real_balance_paise, w.simulated_balance_paise, "
        "COALESCE(SUM(t.amount_paise * CASE WHEN t.type='CREDIT' THEN 1 ELSE -1 END) "
        "  FILTER (WHERE t.fund_type='REAL'), 0) AS real_ledger, "
        "COALESCE(SUM(t.amount_paise * CASE WHEN t.type='CREDIT' THEN 1 ELSE -1 END) "
        "  FILTER (WHERE t.fund_type='SIMULATED'), 0) AS simulated_ledger "
        "FROM wallets w LEFT JOIN wallet_transactions t ON t.wallet_id = w.id GROUP BY w.id "
        "HAVING w.real_balance_paise <> COALESCE(SUM(t.amount_paise * CASE WHEN t.type='CREDIT' THEN 1 ELSE -1 END) "
        "  FILTER (WHERE t.fund_type='REAL'), 0) "
        "OR w.simulated_balance_paise <> COALESCE(SUM(t.amount_paise * CASE WHEN t.type='CREDIT' THEN 1 ELSE -1 END) "
        "  FILTER (WHERE t.fund_type='SIMULATED'), 0)",
    "slot_mirror_drift":
        "SELECT s.id, s.is_occupied FROM dock_slots s "
        "WHERE s.is_occupied <> EXISTS (SELECT 1 FROM vehicles v WHERE v.slot_id = s.id)",
    "vehicle_class_differs_from_dock":
        "SELECT v.id AS vehicle_id, d.id AS dock_id FROM vehicles v JOIN dock_slots s ON s.id = v.slot_id "
        "JOIN docks d ON d.id = s.dock_id WHERE v.is_demo <> d.is_demo",
    "open_ride_class_violation":
        "SELECT r.id, r.activation_source, d.is_demo AS start_dock_is_demo FROM rides r "
        "JOIN docks d ON d.id = r.start_dock_id WHERE r.status = 'ACTIVE' AND ("
        "(r.activation_source = 'SIMULATED' AND NOT d.is_demo) OR (r.activation_source = 'HARDWARE' AND d.is_demo))",
    "active_ride_vehicle_inconsistent":
        "SELECT r.id AS ride_id, v.id AS vehicle_id, v.status, v.slot_id FROM rides r "
        "LEFT JOIN vehicles v ON v.id = r.vehicle_id WHERE r.status = 'ACTIVE' "
        "AND (v.id IS NULL OR v.status <> 'IN_RIDE' OR v.slot_id IS NOT NULL)",
    "in_ride_vehicle_without_active_ride":
        "SELECT v.id FROM vehicles v WHERE v.status = 'IN_RIDE' AND NOT EXISTS "
        "(SELECT 1 FROM rides r WHERE r.vehicle_id = v.id AND r.status = 'ACTIVE')",
    "more_than_one_open_ride_per_user":
        "SELECT user_id, count(*) AS n FROM rides WHERE status IN ('PENDING','ACTIVE') "
        "GROUP BY user_id HAVING count(*) > 1",
}


def _jsonable(value):
    return value if isinstance(value, (int, float, str, bool, type(None))) else str(value)


async def audit(database_url: str) -> dict[str, list[dict]]:
    engine = create_async_engine(database_url)
    findings: dict[str, list[dict]] = {}
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            for name, query in CHECKS.items():
                rows = (await conn.execute(text(query + " LIMIT 100"))).mappings().all()
                findings[name] = [{k: _jsonable(v) for k, v in r.items()} for r in rows]
            await conn.rollback()
    finally:
        await engine.dispose()
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", help="asyncpg URL; defaults to the configured DATABASE_URL")
    parser.add_argument("--json", help="also write the full findings to this file")
    args = parser.parse_args()
    if args.database_url:
        url = args.database_url
    else:
        from app.config import settings

        url = settings.DATABASE_URL.get_secret_value()

    findings = asyncio.run(audit(url))
    dirty = {k: v for k, v in findings.items() if v}
    for name in CHECKS:
        print(f"{'FAIL' if findings[name] else 'ok  '}  {name}: {len(findings[name])}")
    if args.json:
        Path(args.json).write_text(json.dumps(findings, indent=2), encoding="utf-8")
    return 1 if dirty else 0


if __name__ == "__main__":
    sys.exit(main())
