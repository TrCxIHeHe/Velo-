"""S-H11 on PostgreSQL: migration 20261212_0003 and every constraint it adds."""
import uuid

import pytest
from sqlalchemy.exc import DBAPIError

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
from tests.pg.test_migrations_stage1 import HEAD, PRE_STAGE1, Legacy

pytestmark = requires_pg

CHECK_NAMES = {
    "ck_rides_status", "ck_rides_activation_source_value", "ck_rides_activation_source_state",
    "ck_vehicles_status", "ck_vehicles_battery_range", "ck_wallet_txn_type", "ck_wallet_txn_source",
    "ck_wallet_txn_fund_type", "ck_wallet_txn_amount_paise_positive", "ck_wallet_txn_simulated_topup_fund",
    "ck_wallet_txn_topup_fund", "ck_wallet_txn_legacy_opening_fund", "ck_wallet_txn_legacy_topup_fund",
    "ck_wallets_real_nonnegative",
    "ck_wallets_simulated_nonnegative",
}


@pytest.fixture(autouse=True)
def fresh_database():
    reset_database()
    yield


def _constraints() -> set[str]:
    return {r["conname"] for r in rows("SELECT conname FROM pg_constraint WHERE connamespace = 'public'::regnamespace")}


def test_upgrade_from_legacy_syncs_the_slot_mirror_and_adds_constraints():
    upgrade(PRE_STAGE1)
    legacy = Legacy().seed()
    stale = str(uuid.uuid4())
    sql("INSERT INTO dock_slots (id, dock_id, slot_number, is_occupied) VALUES (:id, :d, 2, true)",
        id=stale, d=legacy.ids["dock_b"])  # mirror says occupied, no vehicle holds it
    upgrade(HEAD)
    assert current_revision() == HEAD
    assert scalar("SELECT is_occupied FROM dock_slots WHERE id = :id", id=stale) is False
    assert scalar("SELECT is_occupied FROM dock_slots WHERE id = :id", id=legacy.ids["slot_a1"]) is True
    assert CHECK_NAMES | {"uq_dock_slots_dock_slot_number"} <= _constraints()
    assert scalar("SELECT to_regclass('ix_refresh_tokens_family_id')") is not None


def test_duplicate_slot_number_aborts_and_changes_nothing():
    upgrade(PRE_STAGE1)
    legacy = Legacy().seed()
    sql("INSERT INTO dock_slots (id, dock_id, slot_number) VALUES (:id, :d, 1)",
        id=str(uuid.uuid4()), d=legacy.ids["dock_a"])
    with pytest.raises(RuntimeError, match="uq_dock_slots_dock_slot_number"):
        upgrade(HEAD)
    assert current_revision() == PRE_STAGE1  # _0001.._0003 roll back together


def test_invalid_ride_status_aborts_preflight():
    upgrade(PRE_STAGE1)
    legacy = Legacy().seed()
    sql("UPDATE rides SET status = 'LOST' WHERE id = :id", id=legacy.ids["r_done"])
    with pytest.raises(RuntimeError, match="ck_rides_status"):
        upgrade(HEAD)


def _base_rows() -> dict:
    ids = {k: str(uuid.uuid4()) for k in ("user", "dock", "slot", "vehicle", "wallet")}
    sql("INSERT INTO users (id, firebase_uid, phone_number) VALUES (:id, 'fb', '+911')", id=ids["user"])
    sql("INSERT INTO docks (id, name, location_lat, location_lng, total_slots) VALUES (:id, 'D', 1, 1, 2)",
        id=ids["dock"])
    sql("INSERT INTO dock_slots (id, dock_id, slot_number) VALUES (:id, :d, 1)", id=ids["slot"], d=ids["dock"])
    sql("INSERT INTO vehicles (id, qr_code, vehicle_type, battery_level, status) VALUES (:id, 'q', 'S', 50, 'AVAILABLE')",
        id=ids["vehicle"])
    sql("INSERT INTO wallets (id, user_id) VALUES (:id, :u)", id=ids["wallet"], u=ids["user"])
    return ids


def _ledger(ids, **overrides) -> str:
    values = {"type": "CREDIT", "source": "ADMIN_ADJUSTMENT", "fund_type": "SIMULATED", "amount_paise": 100}
    values |= overrides
    return (
        "INSERT INTO wallet_transactions (id, wallet_id, type, source, fund_type, amount_paise, "
        "balance_after_paise, fund_balance_after_paise) VALUES "
        f"(gen_random_uuid(), '{ids['wallet']}', '{values['type']}', '{values['source']}', "
        f"'{values['fund_type']}', {values['amount_paise']}, 100, 100)"
    )


def _ride(ids, status, source, started) -> str:
    started_sql = "now()" if started else "NULL"
    source_sql = f"'{source}'" if source else "NULL"
    return (
        "INSERT INTO rides (id, user_id, start_dock_id, status, activation_source, started_at) VALUES "
        f"(gen_random_uuid(), '{ids['user']}', '{ids['dock']}', '{status}', {source_sql}, {started_sql})"
    )


VIOLATIONS = {
    "ck_rides_status": lambda i: _ride(i, "LOST", None, False),
    "ck_rides_activation_source_value": lambda i: _ride(i, "ACTIVE", "MANUAL", True),
    "ck_vehicles_status": lambda i: f"UPDATE vehicles SET status = 'STOLEN' WHERE id = '{i['vehicle']}'",
    "ck_vehicles_battery_range": lambda i: f"UPDATE vehicles SET battery_level = 101 WHERE id = '{i['vehicle']}'",
    "ck_wallet_txn_type": lambda i: _ledger(i, type="REFUNDED"),
    "ck_wallet_txn_source": lambda i: _ledger(i, source="BONUS"),
    "ck_wallet_txn_fund_type": lambda i: _ledger(i, fund_type="CASH"),
    "ck_wallet_txn_amount_paise_positive": lambda i: _ledger(i, amount_paise=0),
    "ck_wallet_txn_simulated_topup_fund": lambda i: _ledger(i, source="SIMULATED_TOPUP", fund_type="REAL"),
    "ck_wallet_txn_topup_fund": lambda i: _ledger(i, source="TOPUP", fund_type="SIMULATED"),
    "ck_wallet_txn_legacy_opening_fund": lambda i: _ledger(i, source="LEGACY_OPENING_BALANCE", fund_type="REAL"),
    "ck_wallet_txn_legacy_topup_fund": lambda i: _ledger(i, source="LEGACY_TOPUP", fund_type="REAL"),
    "ck_wallets_real_nonnegative": lambda i: f"UPDATE wallets SET real_balance_paise = -1 WHERE id = '{i['wallet']}'",
    "ck_wallets_simulated_nonnegative":
        lambda i: f"UPDATE wallets SET simulated_balance_paise = -1 WHERE id = '{i['wallet']}'",
    "uq_dock_slots_dock_slot_number":
        lambda i: f"INSERT INTO dock_slots (id, dock_id, slot_number) VALUES (gen_random_uuid(), '{i['dock']}', 1)",
}


@pytest.mark.parametrize("constraint", sorted(VIOLATIONS))
def test_each_constraint_rejects_a_violating_row(constraint):
    upgrade(HEAD)
    ids = _base_rows()
    # An unknown ride status also fails the activation-state CHECK; either
    # rejection proves the row cannot exist (the pre-flight test covers
    # ck_rides_status by name).
    pattern = "ck_rides_(status|activation_source_state)" if constraint == "ck_rides_status" else constraint
    with pytest.raises(DBAPIError, match=pattern):
        sql(VIOLATIONS[constraint](ids))


@pytest.mark.parametrize(
    "status, source, started, allowed",
    [
        ("PENDING", None, False, True),
        ("PENDING", "SIMULATED", False, False),   # PENDING with a source
        ("PENDING", None, True, False),           # PENDING already started
        ("ACTIVE", "SIMULATED", True, True),
        ("ACTIVE", None, True, False),            # ACTIVE without a source
        ("ACTIVE", "HARDWARE", False, False),     # ACTIVE without started_at
        ("COMPLETED", "LEGACY", True, True),
        ("COMPLETED", None, False, False),
        ("CANCELLED", None, False, True),         # never activated
        ("CANCELLED", "SIMULATED", True, True),   # activated, then cancelled by an admin
        ("CANCELLED", "SIMULATED", False, False),
        ("EXPIRED", None, False, True),
        ("EXPIRED", None, True, False),
    ],
)
def test_activation_state_check(status, source, started, allowed):
    upgrade(HEAD)
    ids = _base_rows()
    if allowed:
        sql(_ride(ids, status, source, started))
    else:
        with pytest.raises(DBAPIError, match="ck_rides_activation_source_state"):
            sql(_ride(ids, status, source, started))


def test_0003_downgrade_removes_constraints():
    upgrade(HEAD)
    downgrade("20261212_0002")
    assert not (CHECK_NAMES & _constraints())
    assert scalar(
        "SELECT count(*) FROM information_schema.columns WHERE table_name = 'refresh_tokens' "
        "AND column_name = 'rotated_at'") == 0


def test_audit_invariants_script_reports_and_never_repairs():
    import asyncio

    from scripts.audit_invariants import CHECKS, audit
    from tests.pg.pg_support import PG_URL

    upgrade(HEAD)
    ids = _base_rows()
    findings = asyncio.run(audit(PG_URL))
    assert set(findings) == set(CHECKS)
    assert not any(findings.values()), {k: v for k, v in findings.items() if v}

    sql("UPDATE dock_slots SET is_occupied = true WHERE id = :id", id=ids["slot"])  # stale mirror
    sql("UPDATE vehicles SET status = 'IN_RIDE' WHERE id = :id", id=ids["vehicle"])  # no active ride
    findings = asyncio.run(audit(PG_URL))
    assert [str(f["id"]) for f in findings["slot_mirror_drift"]] == [ids["slot"]]
    assert len(findings["in_ride_vehicle_without_active_ride"]) == 1
    assert scalar("SELECT is_occupied FROM dock_slots WHERE id = :id", id=ids["slot"]) is True  # not repaired
