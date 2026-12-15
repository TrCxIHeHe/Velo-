"""Stage 1: payment_orders (simulated top-up orders; Razorpay retained for Stage 3).

Revision ID: 20261212_0001
Revises: 20261013_0001
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.types import GUID

revision: str = "20261212_0001"
down_revision: str | None = "20261013_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "payment_orders",
        sa.Column("id", GUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", GUID(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="INR", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="PENDING", nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("credited_at", sa.DateTime(), nullable=True),
        sa.Column("wallet_transaction_id", GUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("provider IN ('SIMULATED', 'RAZORPAY')", name="ck_payment_orders_provider"),
        sa.CheckConstraint("amount_paise > 0", name="ck_payment_orders_amount_positive"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'CREDITED', 'EXPIRED', 'CANCELLED')", name="ck_payment_orders_status"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["wallet_transaction_id"], ["wallet_transactions.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("wallet_transaction_id", name="uq_payment_orders_wallet_transaction_id"),
    )
    op.create_index("ix_payment_orders_user_id", "payment_orders", ["user_id"])
    op.create_index("ix_payment_orders_user_created", "payment_orders", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_payment_orders_user_created", table_name="payment_orders")
    op.drop_index("ix_payment_orders_user_id", table_name="payment_orders")
    op.drop_table("payment_orders")
