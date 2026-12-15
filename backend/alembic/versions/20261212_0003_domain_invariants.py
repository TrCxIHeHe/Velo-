"""Stage 1: domain invariants (CHECK/UNIQUE), slot-mirror sync, refresh rotation support.

Revision ID: 20261212_0003
Revises: 20261212_0002

Stage 1 head. Steps (one transaction):
  1. Pre-flight report; aborts on any row that would violate a new constraint.
  2. Mirror sync: dock_slots.is_occupied := EXISTS(vehicle with that slot_id)
     (vehicles.slot_id is canonical); prints the number of corrected rows.
  3. CHECK and UNIQUE constraints (mirrored in the models' __table_args__).
  4. refresh_tokens.rotated_at + index on family_id.

uq_rides_one_open_per_user already exists (20261013_0001) and is asserted by
the PostgreSQL test suite, not recreated.
PostgreSQL only.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "20261212_0003"
down_revision: str | None = "20261212_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TAG = "[20261212_0003]"

RIDE_STATUSES = "('PENDING', 'ACTIVE', 'COMPLETED', 'CANCELLED', 'EXPIRED')"
VEHICLE_STATUSES = "('AVAILABLE', 'IN_RIDE', 'MAINTENANCE')"
LEDGER_SOURCES = (
    "('TOPUP', 'RIDE_FARE', 'REFUND', 'ADMIN_ADJUSTMENT', 'SIMULATED_TOPUP', 'LEGACY_OPENING_BALANCE', "
    "'LEGACY_TOPUP')"
)
ACTIVATION_STATE = (
    "(status = 'PENDING' AND activation_source IS NULL AND started_at IS NULL)"
    " OR (status IN ('ACTIVE', 'COMPLETED') AND activation_source IS NOT NULL AND started_at IS NOT NULL)"
    " OR (status IN ('CANCELLED', 'EXPIRED') AND ("
    "(started_at IS NULL AND activation_source IS NULL)"
    " OR (started_at IS NOT NULL AND activation_source IS NOT NULL)))"
)

# name, table, condition (each must hold for every row)
CHECKS: list[tuple[str, str, str]] = [
    ("ck_rides_status", "rides", f"status IN {RIDE_STATUSES}"),
    ("ck_rides_activation_source_value", "rides",
     "activation_source IS NULL OR activation_source IN ('HARDWARE', 'SIMULATED', 'LEGACY')"),
    ("ck_rides_activation_source_state", "rides", ACTIVATION_STATE),
    ("ck_vehicles_status", "vehicles", f"status IN {VEHICLE_STATUSES}"),
    ("ck_vehicles_battery_range", "vehicles", "battery_level >= 0 AND battery_level <= 100"),
    ("ck_wallet_txn_type", "wallet_transactions", "type IN ('CREDIT', 'DEBIT')"),
    ("ck_wallet_txn_source", "wallet_transactions", f"source IN {LEDGER_SOURCES}"),
    ("ck_wallet_txn_fund_type", "wallet_transactions", "fund_type IN ('REAL', 'SIMULATED')"),
    ("ck_wallet_txn_amount_paise_positive", "wallet_transactions", "amount_paise > 0"),
    ("ck_wallet_txn_simulated_topup_fund", "wallet_transactions",
     "source <> 'SIMULATED_TOPUP' OR fund_type = 'SIMULATED'"),
    ("ck_wallet_txn_topup_fund", "wallet_transactions", "source <> 'TOPUP' OR fund_type = 'REAL'"),
    ("ck_wallet_txn_legacy_opening_fund", "wallet_transactions",
     "source <> 'LEGACY_OPENING_BALANCE' OR fund_type = 'SIMULATED'"),
    ("ck_wallet_txn_legacy_topup_fund", "wallet_transactions",
     "source <> 'LEGACY_TOPUP' OR fund_type = 'SIMULATED'"),
    ("ck_wallets_real_nonnegative", "wallets", "real_balance_paise >= 0"),
    ("ck_wallets_simulated_nonnegative", "wallets", "simulated_balance_paise >= 0"),
]


def _say(message: str) -> None:
    print(f"{TAG} {message}", flush=True)


def _rows(sql: str) -> list[dict]:
    return [dict(r) for r in op.get_bind().execute(sa.text(sql)).mappings().all()]


def _preflight() -> None:
    errors: list[str] = []
    for name, table, condition in CHECKS:
        bad = _rows(f"SELECT * FROM {table} WHERE NOT ({condition}) LIMIT 20")
        if bad:
            sample = [{k: v for k, v in r.items() if k in ("id", "status", "activation_source", "started_at",
                                                          "battery_level", "type", "source", "fund_type",
                                                          "amount_paise", "real_balance_paise",
                                                          "simulated_balance_paise")} for r in bad]
            errors.append(f"  - {name} ({table}): {len(bad)}+ violating row(s): {sample}")
    duplicates = _rows(
        "SELECT dock_id, slot_number, count(*) AS n FROM dock_slots "
        "GROUP BY dock_id, slot_number HAVING count(*) > 1 LIMIT 20"
    )
    if duplicates:
        errors.append(f"  - uq_dock_slots_dock_slot_number: duplicate (dock_id, slot_number): {duplicates}")
    mixed = _rows(
        "SELECT v.id AS vehicle_id, d.id AS dock_id FROM vehicles v "
        "JOIN dock_slots s ON s.id = v.slot_id JOIN docks d ON d.id = s.dock_id "
        "WHERE v.is_demo <> d.is_demo LIMIT 20"
    )
    if mixed:
        errors.append(f"  - vehicle class differs from its dock's class: {mixed}")
    if errors:
        raise RuntimeError(f"{TAG} pre-flight failed; nothing was changed:\n" + "\n".join(errors))
    _say("pre-flight passed")


def _sync_slot_mirror() -> None:
    corrected = op.get_bind().execute(sa.text(
        "UPDATE dock_slots SET is_occupied = EXISTS (SELECT 1 FROM vehicles v WHERE v.slot_id = dock_slots.id) "
        "WHERE is_occupied IS DISTINCT FROM EXISTS (SELECT 1 FROM vehicles v WHERE v.slot_id = dock_slots.id)"
    )).rowcount
    _say(f"slot mirror rows corrected from vehicles.slot_id: {corrected}")


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        raise RuntimeError(f"{TAG} PostgreSQL only")
    _preflight()
    _sync_slot_mirror()
    for name, table, condition in CHECKS:
        op.create_check_constraint(name, table, condition)
    op.create_unique_constraint("uq_dock_slots_dock_slot_number", "dock_slots", ["dock_id", "slot_number"])
    op.add_column("refresh_tokens", sa.Column("rotated_at", sa.DateTime(), nullable=True))
    op.create_index("ix_refresh_tokens_family_id", "refresh_tokens", ["family_id"])
    _say(f"{len(CHECKS)} CHECK constraints and 1 UNIQUE constraint added")


def downgrade() -> None:
    op.drop_index("ix_refresh_tokens_family_id", table_name="refresh_tokens")
    op.drop_column("refresh_tokens", "rotated_at")
    op.drop_constraint("uq_dock_slots_dock_slot_number", "dock_slots", type_="unique")
    for name, table, _ in reversed(CHECKS):
        op.drop_constraint(name, table, type_="check")
