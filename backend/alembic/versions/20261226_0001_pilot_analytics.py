"""Pilot analytics tables, metric functions and views (additive only).

Revision ID: 20261226_0001
Revises: 20261218_0001
"""
import sqlalchemy as sa

from alembic import op
from app.analytics.sql import downgrade_statements, upgrade_statements
from app.types import GUID

revision = "20261226_0001"
down_revision = "20261218_0001"
branch_labels = None
depends_on = None


def _now(name):
    return sa.Column(name, sa.DateTime(), server_default=sa.text("now()"), nullable=False)


def _fk(name, target, **kw):
    return sa.Column(name, GUID(), sa.ForeignKey(target, ondelete="RESTRICT"), **kw)


def _in(column, values):
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values.split()) + ")"


def upgrade():
    op.create_table(
        "analytics_pilots",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        _fk("dock_a_id", "docks.id", nullable=False),
        _fk("dock_b_id", "docks.id", nullable=False),
        sa.Column("signup_open_date", sa.Date(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("lookback_hours", sa.Integer(), server_default="24", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        _now("created_at"),
        sa.CheckConstraint("dock_a_id <> dock_b_id", name="ck_analytics_pilot_docks"),
        sa.CheckConstraint("end_date IS NULL OR end_date >= start_date", name="ck_analytics_pilot_dates"),
        sa.CheckConstraint("signup_open_date <= start_date", name="ck_analytics_pilot_signup_open"),
        sa.CheckConstraint("lookback_hours BETWEEN 1 AND 168", name="ck_analytics_pilot_lookback"),
    )
    op.create_index("uq_analytics_one_active_pilot", "analytics_pilots", ["is_active"], unique=True,
                    postgresql_where=sa.text("is_active"), sqlite_where=sa.text("is_active"))
    op.create_table(
        "analytics_riders",
        _fk("pilot_id", "analytics_pilots.id", primary_key=True),
        _fk("user_id", "users.id", primary_key=True),
        sa.Column("campus", sa.String(10), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        _fk("referred_by", "users.id", nullable=True),
        sa.Column("referral_code", sa.String(8), nullable=False),
        sa.Column("verification", sa.String(10), server_default="PENDING", nullable=False),
        sa.Column("is_test", sa.Boolean(), server_default="false", nullable=False),
        _now("captured_at"),
        sa.CheckConstraint(_in("campus", "BMSCE OTHER"), name="ck_analytics_rider_campus"),
        sa.CheckConstraint(
            _in("source", "PEER_REFERRAL DOCK_OBSERVED WHATSAPP_GROUP CAMPUS_EVENT PAID_AD OTHER"),
            name="ck_analytics_rider_source"),
        sa.CheckConstraint(_in("verification", "PENDING VERIFIED REJECTED"),
                           name="ck_analytics_rider_verification"),
        sa.CheckConstraint("(source = 'PEER_REFERRAL') = (referred_by IS NOT NULL)",
                           name="ck_analytics_rider_referrer"),
        sa.CheckConstraint("referred_by IS NULL OR referred_by <> user_id",
                           name="ck_analytics_rider_no_self"),
        sa.UniqueConstraint("referral_code", name="uq_analytics_rider_code"),
    )
    op.create_table(
        "analytics_prompts",
        sa.Column("id", GUID(), primary_key=True),
        _fk("pilot_id", "analytics_pilots.id", nullable=False),
        _fk("user_id", "users.id", nullable=True),
        sa.Column("channel", sa.String(10), nullable=False),
        sa.Column("evidence", sa.String(10), nullable=False),
        sa.Column("campaign", sa.String(100), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=False),
        sa.Column("dedupe_key", sa.String(80), nullable=False),
        _now("created_at"),
        sa.CheckConstraint(_in("channel", "WHATSAPP PUSH IN_APP SMS IN_PERSON"),
                           name="ck_analytics_prompt_channel"),
        sa.CheckConstraint(_in("evidence", "SENT DELIVERED READ"), name="ck_analytics_prompt_evidence"),
        sa.UniqueConstraint("pilot_id", "dedupe_key", name="uq_analytics_prompt_dedupe"),
    )
    op.create_index("ix_analytics_prompts_lookup", "analytics_prompts", ["pilot_id", "sent_at"])
    op.create_table(
        "analytics_attested_days",
        _fk("pilot_id", "analytics_pilots.id", primary_key=True),
        sa.Column("local_date", sa.Date(), primary_key=True),
        sa.Column("attested_by", sa.String(100), nullable=False),
        _now("attested_at"),
    )
    if op.get_bind().dialect.name == "postgresql":
        for statement in upgrade_statements():
            op.execute(sa.text(statement.replace(":", "\\:")))


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        for statement in downgrade_statements():
            op.execute(sa.text(statement))
    for table in ("analytics_attested_days", "analytics_prompts", "analytics_riders", "analytics_pilots"):
        op.drop_table(table)
