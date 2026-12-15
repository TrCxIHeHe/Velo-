"""Read-only money reconciliation report (Stage 1 cutover, step 5 of the runbook).

Run after `alembic upgrade` and BEFORE opening traffic; an operator signs off
on its output (docs/release/stage1-checklist.md).

    python scripts/money_reconciliation_report.py --out-dir ./reconciliation
    python scripts/money_reconciliation_report.py --database-url postgresql+asyncpg://...

Never writes to the database: the whole report runs in one READ ONLY
transaction. Works in every environment (including production).

Outputs (in --out-dir):
  reconciliation_<UTC ts>.json   summary + every finding
  wallets_<UTC ts>.csv            one row per wallet with all checks

Checks
  * Float vs paise totals (legacy ``balance`` vs real + simulated paise).
  * Each wallet's fund balance vs the signed sum of that fund's ledger rows.
  * Ledger aggregate: ``balance_after_paise`` of each wallet's latest row(s).
  * Rounding deltas: Float values whose paise conversion is not exact.
  * Opening-balance adjustments (LEGACY_OPENING_BALANCE rows).
  * Backup tables (legacy_backup_*) and their row counts.

Exit code: 0 = every wallet reconciles; 1 = at least one fund mismatch;
2 = schema not migrated.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

WALLET_SQL = """
SELECT w.id::text AS wallet_id, w.user_id::text AS user_id, w.currency,
       w.balance AS legacy_balance_float,
       w.real_balance_paise, w.simulated_balance_paise,
       COALESCE(SUM(CASE WHEN t.fund_type = 'REAL' THEN
                CASE WHEN t.type = 'CREDIT' THEN t.amount_paise ELSE -t.amount_paise END END), 0)
           AS real_ledger_sum_paise,
       COALESCE(SUM(CASE WHEN t.fund_type = 'SIMULATED' THEN
                CASE WHEN t.type = 'CREDIT' THEN t.amount_paise ELSE -t.amount_paise END END), 0)
           AS simulated_ledger_sum_paise,
       count(t.id) AS ledger_rows,
       count(t.id) FILTER (WHERE t.source = 'LEGACY_OPENING_BALANCE') AS opening_rows
FROM wallets w
LEFT JOIN wallet_transactions t ON t.wallet_id = w.id
GROUP BY w.id
ORDER BY w.id
"""

ROUNDING_SQL = """
SELECT 'wallets.balance' AS field, count(*) AS rows_with_delta
FROM wallets WHERE balance IS NOT NULL
  AND ROUND(balance::numeric * 100) <> real_balance_paise + simulated_balance_paise
UNION ALL
SELECT 'wallets.balance (sub-paise Float)', count(*)
FROM wallets WHERE balance IS NOT NULL AND balance::numeric * 100 <> ROUND(balance::numeric * 100)
UNION ALL
SELECT 'wallet_transactions.amount', count(*)
FROM wallet_transactions WHERE amount IS NOT NULL AND ROUND(amount::numeric * 100) <> amount_paise
UNION ALL
SELECT 'rides.fare_amount', count(*)
FROM rides WHERE fare_amount IS NOT NULL AND fare_paise IS NOT NULL
  AND ROUND(fare_amount::numeric * 100) <> fare_paise
"""

TOTALS_SQL = """
SELECT COALESCE(SUM(ROUND(balance::numeric * 100)), 0) AS legacy_float_total_paise,
       count(*) FILTER (WHERE balance IS NULL) AS wallets_without_float,
       COALESCE(SUM(real_balance_paise), 0) AS real_total_paise,
       COALESCE(SUM(simulated_balance_paise), 0) AS simulated_total_paise,
       count(*) AS wallets
FROM wallets
"""

OPENING_SQL = """
SELECT type, count(*) AS rows, COALESCE(SUM(amount_paise), 0) AS amount_paise
FROM wallet_transactions WHERE source = 'LEGACY_OPENING_BALANCE' GROUP BY type ORDER BY type
"""

# Every balance_after_paise recorded at each wallet's latest timestamp. Rows
# can share a created_at (no per-wallet sequence exists), so a wallet matches
# when ANY of its latest rows equals the aggregate.
LATEST_AGGREGATE_SQL = """
SELECT t.wallet_id::text AS wallet_id, array_agg(t.balance_after_paise) AS latest_values
FROM wallet_transactions t
JOIN (SELECT wallet_id, max(created_at) AS at FROM wallet_transactions GROUP BY wallet_id) m
  ON m.wallet_id = t.wallet_id AND m.at = t.created_at
GROUP BY t.wallet_id
"""


def _plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else str(value)
    return value


async def build_report(database_url: str) -> dict:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            # First statement of the (auto-begun) transaction: nothing below can write.
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            migrated = (await conn.execute(text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'wallets' AND column_name = 'simulated_balance_paise'"
            ))).scalar_one()
            if not migrated:
                return {"error": "schema not migrated: wallets.simulated_balance_paise is missing"}

            async def q(sql: str) -> list[dict]:
                res = await conn.execute(text(sql))
                return [{k: _plain(v) for k, v in dict(r).items()} for r in res.mappings().all()]

            wallets = await q(WALLET_SQL)
            latest = {r["wallet_id"]: [int(v) for v in r["latest_values"]] for r in await q(LATEST_AGGREGATE_SQL)}
            rounding = await q(ROUNDING_SQL)
            totals = (await q(TOTALS_SQL))[0]
            opening = await q(OPENING_SQL)
            backups = await q(
                "SELECT tablename FROM pg_tables WHERE tablename LIKE 'legacy_backup_%' ORDER BY tablename"
            )
            backup_counts = []
            for b in backups:
                name = b["tablename"]
                count = (await conn.execute(text('SELECT count(*) FROM "' + name.replace('"', '') + '"'))).scalar_one()
                backup_counts.append({"table": name, "rows": int(count)})
            await conn.rollback()
    finally:
        await engine.dispose()

    mismatches = []
    for w in wallets:
        real_ok = w["real_balance_paise"] == w["real_ledger_sum_paise"]
        sim_ok = w["simulated_balance_paise"] == w["simulated_ledger_sum_paise"]
        aggregate = w["real_balance_paise"] + w["simulated_balance_paise"]
        last = latest.get(w["wallet_id"])
        aggregate_ok = last is None or aggregate in last
        w.update(
            aggregate_paise=aggregate,
            latest_rows_balance_after_paise=last,
            real_reconciles=real_ok,
            simulated_reconciles=sim_ok,
            latest_aggregate_matches=aggregate_ok,
        )
        if not (real_ok and sim_ok):
            mismatches.append(w)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "totals": totals,
        "float_vs_paise_total_delta": totals["legacy_float_total_paise"]
        - (totals["real_total_paise"] + totals["simulated_total_paise"]),
        "rounding_deltas": rounding,
        "opening_balance_adjustments": opening,
        "backup_tables": backup_counts,
        "wallets_checked": len(wallets),
        "fund_mismatches": len(mismatches),
        "fund_mismatch_wallets": mismatches,
        "latest_aggregate_mismatches": sum(1 for w in wallets if not w["latest_aggregate_matches"]),
        "wallets": wallets,
    }


def write_outputs(report: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    json_path = out_dir / f"reconciliation_{ts}.json"
    csv_path = out_dir / f"wallets_{ts}.csv"
    wallets = report.get("wallets", [])
    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        if wallets:
            writer = csv.DictWriter(fh, fieldnames=list(wallets[0].keys()))
            writer.writeheader()
            writer.writerows(wallets)
    return json_path, csv_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", help="asyncpg URL; defaults to the configured DATABASE_URL")
    parser.add_argument("--out-dir", default="reconciliation", help="directory for the JSON and CSV output")
    args = parser.parse_args()

    if args.database_url:
        url = args.database_url
    else:
        from app.config import settings

        url = settings.DATABASE_URL.get_secret_value()

    report = asyncio.run(build_report(url))
    if "error" in report:
        print(report["error"], file=sys.stderr)
        return 2
    json_path, csv_path = write_outputs(report, Path(args.out_dir))
    print(json.dumps({k: report[k] for k in (
        "totals", "float_vs_paise_total_delta", "rounding_deltas", "opening_balance_adjustments",
        "backup_tables", "wallets_checked", "fund_mismatches", "latest_aggregate_mismatches",
    )}, indent=2, default=str))
    print(f"written: {json_path}\nwritten: {csv_path}")
    return 1 if report["fund_mismatches"] else 0


if __name__ == "__main__":
    sys.exit(main())
