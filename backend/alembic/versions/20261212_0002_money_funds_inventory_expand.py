"""Stage 1 EXPAND: paise money, isolated REAL/SIMULATED funds, demo inventory, activation source.

Revision ID: 20261212_0002
Revises: 20261212_0001

Additive only: the legacy Float money columns are KEPT (made nullable). The
contract migration that drops them is deferred to a later release after
reconciliation sign-off (docs/release/deferred-contract-migration.md).

Steps (all in one transaction; any failure rolls everything back):
  1. Pre-flight report; aborts on data that cannot be migrated safely.
  2. Collision-safe backup tables legacy_backup_wallets_<UTC ts> and
     legacy_backup_wallet_transactions_<UTC ts> (never dropped by Stage 1).
  3. Add columns.
  4. Backfill: every existing balance and ledger row becomes SIMULATED
     (including razorpay:* references; no prefix inference); REAL = 0.
     Legacy TOPUP rows are relabelled LEGACY_TOPUP (SIMULATED-only), so the
     source TOPUP always means REAL money from Stage 1 on; the original
     source stays in the backup table.
     Activated rides become activation_source = LEGACY.
  5. Opening-balance reconciliation: one LEGACY_OPENING_BALANCE ledger row
     (+ audit row) per wallet whose stored balance differs from its ledger
     sum. Stored balances are never altered.
  6. NOT NULL on the new ledger columns; legacy Float columns nullable.
  7. Summary.

PRODUCTION ROLLBACK = restore the pre-upgrade pg_dump. downgrade() exists for
development/test only.

PostgreSQL only.
"""
from collections.abc import Sequence
from datetime import datetime, timezone

import sqlalchemy as sa

from alembic import op

revision: str = "20261212_0002"
down_revision: str | None = "20261212_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TAG = "[20261212_0002]"


def _say(message: str) -> None:
    print(f"{TAG} {message}", flush=True)


def _rows(sql: str, **params) -> list[dict]:
    return [dict(r) for r in op.get_bind().execute(sa.text(sql), params).mappings().all()]


def _scalar(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params).scalar()


# ── 1. Pre-flight ────────────────────────────────────────────────────────────
PREFLIGHT_CHECKS: list[tuple[str, str]] = [
    # Wallets / ledger
    ("negative wallet balance",
     "SELECT id, user_id, balance FROM wallets WHERE balance < 0"),
    ("wallet balance is NULL",
     "SELECT id, user_id FROM wallets WHERE balance IS NULL"),
    ("reference_id already uses the reserved 'legacy-opening:' prefix",
     "SELECT id, reference_id FROM wallet_transactions WHERE reference_id LIKE 'legacy-opening:%'"),
    ("duplicate reference_id",
     ("SELECT reference_id, count(*) AS n FROM wallet_transactions "
      "WHERE reference_id IS NOT NULL GROUP BY reference_id HAVING count(*) > 1")),
    ("ledger amount NULL or not positive",
     "SELECT id, amount FROM wallet_transactions WHERE amount IS NULL OR amount <= 0"),
    ("ledger amount rounds to 0 paise",
     "SELECT id, amount FROM wallet_transactions WHERE amount > 0 AND ROUND(amount::numeric * 100) = 0"),
    ("ledger balance_after is NULL",
     "SELECT id FROM wallet_transactions WHERE balance_after IS NULL"),
    ("ledger type is not CREDIT/DEBIT",
     "SELECT id, type FROM wallet_transactions WHERE type NOT IN ('CREDIT', 'DEBIT')"),
    # Ride activation history
    ("ACTIVE/COMPLETED ride without started_at",
     "SELECT id, status FROM rides WHERE status IN ('ACTIVE', 'COMPLETED') AND started_at IS NULL"),
    ("PENDING ride with started_at",
     "SELECT id FROM rides WHERE status = 'PENDING' AND started_at IS NOT NULL"),
    # ACTIVE rides must be endable under the LEGACY rules afterwards
    ("ACTIVE ride without vehicle",
     "SELECT id FROM rides WHERE status = 'ACTIVE' AND vehicle_id IS NULL"),
    ("ACTIVE ride references a missing vehicle",
     ("SELECT r.id, r.vehicle_id FROM rides r LEFT JOIN vehicles v ON v.id = r.vehicle_id "
      "WHERE r.status = 'ACTIVE' AND r.vehicle_id IS NOT NULL AND v.id IS NULL")),
    ("ACTIVE ride vehicle is not IN_RIDE or is still in a slot",
     ("SELECT r.id AS ride_id, v.id AS vehicle_id, v.status, v.slot_id FROM rides r "
      "JOIN vehicles v ON v.id = r.vehicle_id "
      "WHERE r.status = 'ACTIVE' AND (v.status <> 'IN_RIDE' OR v.slot_id IS NOT NULL)")),
    ("vehicle referenced by more than one open ride",
     ("SELECT vehicle_id, count(*) AS n FROM rides WHERE status IN ('PENDING', 'ACTIVE') "
      "AND vehicle_id IS NOT NULL GROUP BY vehicle_id HAVING count(*) > 1")),
    ("ACTIVE ride start dock missing",
     ("SELECT r.id FROM rides r LEFT JOIN docks d ON d.id = r.start_dock_id "
      "WHERE r.status = 'ACTIVE' AND d.id IS NULL")),
    ("ACTIVE ride has no other active dock to end at",
     ("SELECT r.id FROM rides r WHERE r.status = 'ACTIVE' AND NOT EXISTS "
      "(SELECT 1 FROM docks d WHERE d.is_active AND d.id <> r.start_dock_id)")),
]


def _preflight() -> None:
    errors: list[str] = []
    for label, sql in PREFLIGHT_CHECKS:
        found = _rows(sql)
        if found:
            errors.append(f"  - {label}: {len(found)} row(s); first {min(len(found), 20)}: {found[:20]}")

    counts = _rows(
        "SELECT (SELECT count(*) FROM wallets) AS wallets, "
        "(SELECT count(*) FROM wallet_transactions) AS ledger_rows, "
        "(SELECT count(DISTINCT wallet_id) FROM wallet_transactions) AS wallets_with_ledger, "
        "(SELECT count(*) FROM rides WHERE status = 'ACTIVE') AS active_rides, "
        "(SELECT count(*) FROM rides WHERE status = 'PENDING') AS pending_rides, "
        "(SELECT count(*) FROM wallets WHERE balance IS NOT NULL "
        "   AND balance::numeric * 100 <> ROUND(balance::numeric * 100)) AS wallets_with_sub_paise_balance"
    )[0]
    _say(f"pre-flight counts: {counts}")
    if errors:
        raise RuntimeError(
            f"{TAG} pre-flight failed; nothing was changed. Fix the data and re-run:\n" + "\n".join(errors)
        )
    _say("pre-flight passed")


# ── 2. Backup ────────────────────────────────────────────────────────────────
def _backup() -> tuple[str, str]:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    names = (f"legacy_backup_wallets_{ts}", f"legacy_backup_wallet_transactions_{ts}")
    for name in names:
        if _scalar("SELECT to_regclass(:name)", name=name) is not None:
            raise RuntimeError(f"{TAG} backup table {name} already exists; refusing to overwrite. Re-run later.")
    op.execute(sa.text(f'CREATE TABLE "{names[0]}" AS SELECT * FROM wallets'))
    op.execute(sa.text(f'CREATE TABLE "{names[1]}" AS SELECT * FROM wallet_transactions'))
    for name in names:
        count = _scalar('SELECT count(*) FROM "' + name + '"')
        _say(f"backup {name}: {count} rows")
    return names


# ── 3. Columns ───────────────────────────────────────────────────────────────
def _add_columns() -> None:
    op.add_column("wallets", sa.Column("real_balance_paise", sa.BigInteger(), server_default="0", nullable=False))
    op.add_column(
        "wallets", sa.Column("simulated_balance_paise", sa.BigInteger(), server_default="0", nullable=False)
    )
    op.add_column("wallet_transactions", sa.Column("amount_paise", sa.BigInteger(), nullable=True))
    op.add_column("wallet_transactions", sa.Column("balance_after_paise", sa.BigInteger(), nullable=True))
    op.add_column("wallet_transactions", sa.Column("fund_balance_after_paise", sa.BigInteger(), nullable=True))
    op.add_column("wallet_transactions", sa.Column("fund_type", sa.String(length=10), nullable=True))
    op.add_column("rides", sa.Column("fare_paise", sa.BigInteger(), nullable=True))
    op.add_column("rides", sa.Column("activation_source", sa.String(length=12), nullable=True))
    op.add_column("docks", sa.Column("is_demo", sa.Boolean(), server_default="false", nullable=False))
    op.add_column("vehicles", sa.Column("is_demo", sa.Boolean(), server_default="false", nullable=False))


# ── 4. Backfill ──────────────────────────────────────────────────────────────
def _backfill() -> None:
    # float8 -> numeric uses the shortest exact decimal (15 significant
    # digits), then ROUND(numeric) rounds half away from zero (= half-up).
    op.execute(sa.text(
        "UPDATE wallets SET simulated_balance_paise = ROUND(balance::numeric * 100), real_balance_paise = 0"
    ))
    op.execute(sa.text(
        "UPDATE wallet_transactions SET "
        "amount_paise = ROUND(amount::numeric * 100), "
        "balance_after_paise = ROUND(balance_after::numeric * 100), "
        "fund_balance_after_paise = ROUND(balance_after::numeric * 100), "
        "fund_type = 'SIMULATED'"
    ))
    relabelled = op.get_bind().execute(sa.text(
        "UPDATE wallet_transactions SET source = 'LEGACY_TOPUP' WHERE source = 'TOPUP'"
    )).rowcount
    _say(f"legacy TOPUP ledger rows relabelled LEGACY_TOPUP (SIMULATED): {relabelled}")
    op.execute(sa.text(
        "UPDATE rides SET fare_paise = ROUND(fare_amount::numeric * 100) WHERE fare_amount IS NOT NULL"
    ))
    active = _scalar("SELECT count(*) FROM rides WHERE status = 'ACTIVE'")
    legacy = op.get_bind().execute(sa.text(
        "UPDATE rides SET activation_source = 'LEGACY' "
        "WHERE status IN ('ACTIVE', 'COMPLETED') "
        "   OR (status IN ('CANCELLED', 'EXPIRED') AND started_at IS NOT NULL)"
    )).rowcount
    pending = _scalar("SELECT count(*) FROM rides WHERE status = 'PENDING'")
    _say(f"rides marked LEGACY: {legacy} (ACTIVE -> LEGACY: {active}); PENDING left unactivated: {pending}")


# ── 5. Opening-balance reconciliation ────────────────────────────────────────
OPENING_BALANCE_SQL = """
WITH diffs AS (
    SELECT w.id AS wallet_id, w.user_id, w.simulated_balance_paise AS bal,
           w.simulated_balance_paise - COALESCE(SUM(
               CASE WHEN t.type = 'CREDIT' THEN t.amount_paise ELSE -t.amount_paise END
           ), 0) AS diff
    FROM wallets w
    LEFT JOIN wallet_transactions t ON t.wallet_id = w.id
    GROUP BY w.id, w.user_id, w.simulated_balance_paise
),
ins AS (
    INSERT INTO wallet_transactions (
        id, wallet_id, type, source, amount, balance_after,
        amount_paise, balance_after_paise, fund_balance_after_paise, fund_type,
        reference_id, note, created_at
    )
    SELECT gen_random_uuid(), wallet_id,
           CASE WHEN diff > 0 THEN 'CREDIT' ELSE 'DEBIT' END,
           'LEGACY_OPENING_BALANCE',
           abs(diff) / 100.0, bal / 100.0,
           abs(diff), bal, bal, 'SIMULATED',
           'legacy-opening:' || wallet_id::text,
           'Stage 1 opening balance: stored balance minus ledger sum = ' || diff || ' paise',
           now()
    FROM diffs
    WHERE diff <> 0
    RETURNING wallet_id, type, amount_paise
)
INSERT INTO audit_logs (id, user_id, action, resource_type, resource_id, meta, created_at)
SELECT gen_random_uuid(), d.user_id, 'LEGACY_OPENING_BALANCE', 'wallet', i.wallet_id::text,
       'type=' || i.type || ' amount_paise=' || i.amount_paise || ' fund=SIMULATED', now()
FROM ins i
JOIN diffs d ON d.wallet_id = i.wallet_id
"""


def _opening_balances() -> None:
    op.execute(sa.text(OPENING_BALANCE_SQL))
    summary = _rows(
        "SELECT type, count(*) AS rows, COALESCE(SUM(amount_paise), 0) AS paise "
        "FROM wallet_transactions WHERE source = 'LEGACY_OPENING_BALANCE' GROUP BY type ORDER BY type"
    )
    _say(f"opening-balance adjustments: {summary or 'none'}")


# ── 6. Constraints after backfill ────────────────────────────────────────────
def _tighten() -> None:
    for column in ("amount_paise", "balance_after_paise", "fund_balance_after_paise"):
        op.alter_column("wallet_transactions", column, existing_type=sa.BigInteger(), nullable=False)
    op.alter_column("wallet_transactions", "fund_type", existing_type=sa.String(length=10), nullable=False)
    op.alter_column(
        "wallets", "balance", existing_type=sa.Float(), nullable=True, existing_server_default=sa.text("0")
    )
    op.alter_column("wallet_transactions", "amount", existing_type=sa.Float(), nullable=True)
    op.alter_column("wallet_transactions", "balance_after", existing_type=sa.Float(), nullable=True)


# ── 7. Summary ───────────────────────────────────────────────────────────────
def _summary(backups: tuple[str, str]) -> None:
    before = _scalar(f'SELECT COALESCE(SUM(ROUND(balance::numeric * 100)), 0) FROM "{backups[0]}"')
    after = _rows(
        "SELECT COALESCE(SUM(real_balance_paise), 0) AS real_paise, "
        "COALESCE(SUM(simulated_balance_paise), 0) AS simulated_paise FROM wallets"
    )[0]
    _say(f"totals: before (Float, rounded to paise) = {before}; after = {after}")
    _say(f"backup tables kept: {backups[0]}, {backups[1]}")
    if int(before) != int(after["real_paise"]) + int(after["simulated_paise"]):
        raise RuntimeError(f"{TAG} totals differ after backfill; rolled back")


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        raise RuntimeError(f"{TAG} PostgreSQL only")
    _preflight()
    backups = _backup()
    _add_columns()
    _backfill()
    _opening_balances()
    _tighten()
    _summary(backups)


def downgrade() -> None:
    """Development/test only. Production rollback is the pre-upgrade pg_dump.

    Rebuilds the Float columns from paise (so rows written after the upgrade
    survive), removes the opening-balance rows, then drops the new columns.
    The REAL/SIMULATED split is lost. Backup tables are never dropped.
    """
    op.execute(sa.text(
        "UPDATE wallets SET balance = (real_balance_paise + simulated_balance_paise) / 100.0"
    ))
    op.execute(sa.text(
        "UPDATE wallet_transactions SET amount = amount_paise / 100.0 WHERE amount IS NULL"
    ))
    op.execute(sa.text(
        "UPDATE wallet_transactions SET balance_after = balance_after_paise / 100.0 WHERE balance_after IS NULL"
    ))
    op.execute(sa.text(
        "UPDATE rides SET fare_amount = fare_paise / 100.0 WHERE fare_amount IS NULL AND fare_paise IS NOT NULL"
    ))
    op.execute(sa.text("DELETE FROM wallet_transactions WHERE source = 'LEGACY_OPENING_BALANCE'"))
    op.execute(sa.text("UPDATE wallet_transactions SET source = 'TOPUP' WHERE source = 'LEGACY_TOPUP'"))
    op.alter_column("wallet_transactions", "balance_after", existing_type=sa.Float(), nullable=False)
    op.alter_column("wallet_transactions", "amount", existing_type=sa.Float(), nullable=False)
    op.alter_column(
        "wallets", "balance", existing_type=sa.Float(), nullable=False, existing_server_default=sa.text("0")
    )
    op.drop_column("vehicles", "is_demo")
    op.drop_column("docks", "is_demo")
    op.drop_column("rides", "activation_source")
    op.drop_column("rides", "fare_paise")
    for column in ("fund_type", "fund_balance_after_paise", "balance_after_paise", "amount_paise"):
        op.drop_column("wallet_transactions", column)
    op.drop_column("wallets", "simulated_balance_paise")
    op.drop_column("wallets", "real_balance_paise")
    _say("downgraded; legacy_backup_* tables are kept on purpose")
