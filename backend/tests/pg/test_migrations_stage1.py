"""Stage 1 migrations on real PostgreSQL (S-H05/S-H06 schema).

Covers: fresh upgrade to head; upgrade from 20261013_0001 with seeded legacy
Float data; pre-flight aborts (nothing changed); collision-safe backups;
upgrade -> downgrade -> upgrade with two distinct backup sets.
"""
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.pg.pg_support import (
    current_revision,
    downgrade,
    requires_pg,
    reset_database,
    rows,
    scalar,
    sql,
    upgrade,
)

pytestmark = requires_pg

PRE_STAGE1 = "20261013_0001"
EXPAND = "20261212_0002"
HEAD = "20261212_0003"  # Stage 1 head


@pytest.fixture(autouse=True)
def fresh_database():
    reset_database()
    yield


def _backup_tables() -> list[str]:
    return [r["tablename"] for r in rows(
        "SELECT tablename FROM pg_tables WHERE tablename LIKE 'legacy_backup_%' ORDER BY tablename"
    )]


class Legacy:
    """Seeds a realistic pre-Stage-1 dataset at revision 20261013_0001."""

    def __init__(self) -> None:
        self.ids = {k: str(uuid.uuid4()) for k in (
            "u1", "u2", "u3", "u_nowallet", "dock_a", "dock_b", "slot_a1", "slot_b1",
            "v_active", "v_docked", "w1", "w2", "w3",
            "r_active", "r_done", "r_pending", "r_cancel_started", "r_expired",
        )}

    def seed(self, **overrides) -> "Legacy":
        i = self.ids
        # Columns are naive UTC (timestamp without time zone).
        now = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc).replace(tzinfo=None)
        for key, phone in (("u1", "+911"), ("u2", "+912"), ("u3", "+913"), ("u_nowallet", "+914")):
            sql("INSERT INTO users (id, firebase_uid, phone_number) VALUES (:id, :fb, :ph)",
                id=i[key], fb=f"fb-{key}", ph=phone)
        for key, name in (("dock_a", "A"), ("dock_b", "B")):
            sql("INSERT INTO docks (id, name, location_lat, location_lng, total_slots) "
                "VALUES (:id, :n, 12.9, 77.5, 2)", id=i[key], n=name)
        sql("INSERT INTO dock_slots (id, dock_id, slot_number, is_occupied) VALUES (:id, :d, 1, true)",
            id=i["slot_a1"], d=i["dock_a"])
        sql("INSERT INTO dock_slots (id, dock_id, slot_number, is_occupied) VALUES (:id, :d, 1, false)",
            id=i["slot_b1"], d=i["dock_b"])
        sql("INSERT INTO vehicles (id, qr_code, vehicle_type, battery_level, status, slot_id) "
            "VALUES (:id, 'QR-ACTIVE', 'SCOOTER', 80, :st, NULL)",
            id=i["v_active"], st=overrides.get("active_vehicle_status", "IN_RIDE"))
        sql("INSERT INTO vehicles (id, qr_code, vehicle_type, battery_level, status, slot_id) "
            "VALUES (:id, 'QR-DOCKED', 'SCOOTER', 90, 'AVAILABLE', :s)", id=i["v_docked"], s=i["slot_a1"])

        # w1: ledger explains 150.00 of a stored 150.10 (one razorpay:* row).
        # w2: Float artefact 0.1 + 0.2 and no ledger at all.
        # w3: fully explained by its ledger.
        sql("INSERT INTO wallets (id, user_id, balance) VALUES (:id, :u, :b)",
            id=i["w1"], u=i["u1"], b=overrides.get("w1_balance", 150.10))
        sql("INSERT INTO wallets (id, user_id, balance) VALUES (:id, :u, :b)",
            id=i["w2"], u=i["u2"], b=0.1 + 0.2)
        sql("INSERT INTO wallets (id, user_id, balance) VALUES (:id, :u, 20.0)", id=i["w3"], u=i["u3"])
        ledger = [
            (i["w1"], "CREDIT", "TOPUP", 100.0, 100.0, "manual-1"),
            (i["w1"], "CREDIT", "TOPUP", 50.0, 150.0, "razorpay:pay_ABC"),
            (i["w3"], "CREDIT", "TOPUP", 50.0, 50.0, None),
            (i["w3"], "DEBIT", "RIDE_FARE", 30.0, 20.0, None),
        ]
        for w, typ, src, amount, after, ref in ledger:
            sql("INSERT INTO wallet_transactions (id, wallet_id, type, source, amount, balance_after, reference_id) "
                "VALUES (:id, :w, :t, :s, :a, :b, :r)",
                id=str(uuid.uuid4()), w=w, t=typ, s=src, a=amount, b=after, r=ref)

        def ride(key, status, started, vehicle=None, fare=None):
            sql("INSERT INTO rides (id, user_id, vehicle_id, start_dock_id, status, started_at, fare_amount, created_at) "
                "VALUES (:id, :u, :v, :d, :st, :sa, :f, :c)",
                id=i[key], u=i["u3"] if key != "r_active" else i["u1"], v=vehicle, d=i["dock_a"],
                st=status, sa=started, f=fare, c=now)

        ride("r_active", "ACTIVE", overrides.get("active_started_at", now), vehicle=i["v_active"])
        ride("r_done", "COMPLETED", now - timedelta(days=1), fare=12.5)
        ride("r_cancel_started", "CANCELLED", now - timedelta(days=2))
        ride("r_expired", "EXPIRED", None)
        sql("INSERT INTO rides (id, user_id, start_dock_id, status, created_at) "
            "VALUES (:id, :u, :d, 'PENDING', :c)", id=i["r_pending"], u=i["u2"], d=i["dock_a"], c=now)
        return self


def test_fresh_upgrade_to_head():
    # Stage 1 head explicitly; later heads are covered by their own suites
    # (test_migrations_stage2_devices.py).
    upgrade(HEAD)
    assert current_revision() == HEAD
    assert scalar("SELECT to_regclass('payment_orders')") is not None
    assert len(_backup_tables()) == 2


def test_upgrade_from_pre_stage1_with_legacy_data():
    upgrade(PRE_STAGE1)
    legacy = Legacy().seed()
    i = legacy.ids
    upgrade(EXPAND)
    assert current_revision() == EXPAND

    wallets = {str(r["id"]): r for r in rows(
        "SELECT id, real_balance_paise, simulated_balance_paise, balance FROM wallets")}
    assert {w: (v["real_balance_paise"], v["simulated_balance_paise"]) for w, v in wallets.items()} == {
        i["w1"]: (0, 15010), i["w2"]: (0, 30), i["w3"]: (0, 2000),
    }
    # User without a wallet row is untouched.
    assert scalar("SELECT count(*) FROM wallets WHERE user_id = :u", u=i["u_nowallet"]) == 0

    # Every ledger row is SIMULATED, including razorpay:* (no prefix inference).
    assert scalar("SELECT count(*) FROM wallet_transactions WHERE fund_type <> 'SIMULATED'") == 0
    assert scalar("SELECT amount_paise FROM wallet_transactions WHERE reference_id = 'razorpay:pay_ABC'") == 5000
    # Legacy top-ups keep their history but can never read as REAL money.
    assert scalar("SELECT count(*) FROM wallet_transactions WHERE source = 'TOPUP'") == 0
    assert scalar("SELECT count(*) FROM wallet_transactions WHERE source = 'LEGACY_TOPUP'") == 3

    opening = rows("SELECT wallet_id, type, amount_paise, balance_after_paise, fund_balance_after_paise, "
                   "reference_id FROM wallet_transactions WHERE source = 'LEGACY_OPENING_BALANCE'")
    assert {(str(r["wallet_id"]), r["type"], r["amount_paise"], r["balance_after_paise"]) for r in opening} == {
        (i["w1"], "CREDIT", 10, 15010), (i["w2"], "CREDIT", 30, 30),
    }
    assert all(r["reference_id"] == f"legacy-opening:{r['wallet_id']}" for r in opening)
    audits = rows("SELECT user_id, resource_id FROM audit_logs WHERE action = 'LEGACY_OPENING_BALANCE'")
    assert {str(a["user_id"]) for a in audits} == {i["u1"], i["u2"]}

    # The ledger now explains every stored balance exactly.
    mismatches = rows(
        "SELECT w.id FROM wallets w LEFT JOIN wallet_transactions t ON t.wallet_id = w.id "
        "GROUP BY w.id, w.simulated_balance_paise HAVING w.simulated_balance_paise <> "
        "COALESCE(SUM(CASE WHEN t.type = 'CREDIT' THEN t.amount_paise ELSE -t.amount_paise END), 0)"
    )
    assert mismatches == []

    sources = {str(r["id"]): r["activation_source"] for r in rows("SELECT id, activation_source FROM rides")}
    assert sources == {
        i["r_active"]: "LEGACY", i["r_done"]: "LEGACY", i["r_cancel_started"]: "LEGACY",
        i["r_pending"]: None, i["r_expired"]: None,
    }
    assert scalar("SELECT fare_paise FROM rides WHERE id = :id", id=i["r_done"]) == 1250
    assert scalar("SELECT count(*) FROM docks WHERE is_demo") == 0
    assert scalar("SELECT count(*) FROM vehicles WHERE is_demo") == 0

    backups = _backup_tables()
    assert len(backups) == 2
    wallets_backup = next(b for b in backups if b.startswith("legacy_backup_wallets_"))
    ledger_backup = next(b for b in backups if b.startswith("legacy_backup_wallet_transactions_"))
    assert scalar(f'SELECT count(*) FROM "{wallets_backup}"') == 3
    assert scalar(f'SELECT count(*) FROM "{ledger_backup}"') == 4

    nullable = {r["column_name"]: r["is_nullable"] for r in rows(
        "SELECT column_name, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'wallet_transactions'")}
    assert nullable["amount_paise"] == nullable["fund_type"] == "NO"
    assert nullable["amount"] == nullable["balance_after"] == "YES"


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"w1_balance": -5.0}, "negative wallet balance"),
        ({"active_started_at": None}, "ACTIVE/COMPLETED ride without started_at"),
        ({"active_vehicle_status": "AVAILABLE"}, "ACTIVE ride vehicle is not IN_RIDE"),
    ],
    ids=["negative-balance", "active-without-started-at", "active-vehicle-not-in-ride"],
)
def test_preflight_aborts_and_changes_nothing(overrides, expected):
    upgrade(PRE_STAGE1)
    Legacy().seed(**overrides)
    with pytest.raises(RuntimeError, match=expected):
        upgrade(EXPAND)
    assert current_revision() == PRE_STAGE1
    assert _backup_tables() == []
    assert scalar("SELECT to_regclass('payment_orders')") is None


def test_preflight_rejects_reserved_reference_prefix():
    upgrade(PRE_STAGE1)
    legacy = Legacy().seed()
    sql("UPDATE wallet_transactions SET reference_id = 'legacy-opening:x' WHERE reference_id = 'manual-1'")
    with pytest.raises(RuntimeError, match="legacy-opening"):
        upgrade(EXPAND)
    assert current_revision() == PRE_STAGE1
    assert legacy.ids  # seeded data still present
    assert scalar("SELECT count(*) FROM wallets") == 3


def test_existing_backup_name_aborts_instead_of_overwriting():
    upgrade("20261212_0001")
    now = datetime.now(timezone.utc)
    # Cover a generous window so a slow, loaded run still collides (the
    # migration names backups by the UTC second it reaches that step).
    for offset in range(120):
        ts = (now + timedelta(seconds=offset)).strftime("%Y%m%d%H%M%S")
        sql(f'CREATE TABLE "legacy_backup_wallets_{ts}" (marker int)')
    with pytest.raises(RuntimeError, match="already exists"):
        upgrade(EXPAND)
    assert current_revision() == "20261212_0001"


def test_upgrade_downgrade_upgrade_keeps_two_distinct_backup_sets():
    upgrade(PRE_STAGE1)
    Legacy().seed()
    upgrade(EXPAND)
    first = _backup_tables()
    downgrade("20261212_0001")
    # Downgrade rebuilt Float values and removed only the opening rows.
    assert scalar("SELECT count(*) FROM wallet_transactions") == 4
    assert abs(scalar("SELECT balance FROM wallets WHERE balance > 150")) == pytest.approx(150.10)
    assert _backup_tables() == first  # never dropped
    time.sleep(1.1)  # backup names have one-second resolution
    upgrade(EXPAND)
    second = _backup_tables()
    assert len(second) == 4 and set(first) < set(second)
    for name in second:
        expected = 3 if name.startswith("legacy_backup_wallets_") else 4
        assert scalar(f'SELECT count(*) FROM "{name}"') == expected
    # Re-upgrade produced the same reconciled state again.
    assert scalar("SELECT count(*) FROM wallet_transactions WHERE source = 'LEGACY_OPENING_BALANCE'") == 2


def test_expand_downgrade_restores_legacy_schema():
    upgrade(EXPAND)
    downgrade(PRE_STAGE1)
    columns = {r["column_name"] for r in rows(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'wallets'")}
    assert "real_balance_paise" not in columns and "balance" in columns
    assert scalar("SELECT to_regclass('payment_orders')") is None
    assert len(_backup_tables()) == 2


def test_reconciliation_report_on_migrated_legacy_data(tmp_path):
    import asyncio

    from scripts.money_reconciliation_report import build_report, write_outputs
    from tests.pg.pg_support import PG_URL

    upgrade(PRE_STAGE1)
    legacy = Legacy().seed()
    upgrade(EXPAND)

    report = asyncio.run(build_report(PG_URL))
    assert report["wallets_checked"] == 3
    assert report["fund_mismatches"] == 0
    assert report["latest_aggregate_mismatches"] == 0
    assert report["float_vs_paise_total_delta"] == 0
    assert {r["type"]: r["amount_paise"] for r in report["opening_balance_adjustments"]} == {"CREDIT": 40}
    assert len(report["backup_tables"]) == 2
    json_path, csv_path = write_outputs(report, tmp_path)
    assert json_path.exists() and csv_path.read_text().count("\n") == 4

    # A tampered balance is reported, never repaired.
    sql("UPDATE wallets SET simulated_balance_paise = simulated_balance_paise + 1 WHERE id = :id",
        id=legacy.ids["w3"])
    report = asyncio.run(build_report(PG_URL))
    assert report["fund_mismatches"] == 1
    assert report["fund_mismatch_wallets"][0]["wallet_id"] == legacy.ids["w3"]
