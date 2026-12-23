"""Stage 2 (HW-H01): dock device registry and public-key credentials.

Revision ID: 20261218_0001
Revises: 20261212_0003

Additive only: two new tables, no change to existing rows. Safe to apply
while the Stage 1 application is running (it does not read these tables).

* dock_devices: one physical ESP32-S3 gateway per dock (partial UNIQUE index
  allows one non-revoked device per dock; revoked rows are kept for audit).
* device_credentials: ECDSA P-256 PUBLIC keys only. No secret is stored.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.types import GUID

revision: str = "20261218_0001"
down_revision: str | None = "20261212_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LIVE = "status <> 'REVOKED'"


def upgrade() -> None:
    op.create_table(
        "dock_devices",
        sa.Column("id", GUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("dock_id", GUID(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("hardware_serial", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="PENDING", nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("activated_at", sa.DateTime(), nullable=True),
        sa.Column("deactivated_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'ACTIVE', 'INACTIVE', 'REVOKED')", name="ck_dock_devices_status"
        ),
        sa.ForeignKeyConstraint(["dock_id"], ["docks.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("hardware_serial", name="uq_dock_devices_hardware_serial"),
    )
    op.create_index("ix_dock_devices_dock_id", "dock_devices", ["dock_id"])
    op.create_index(
        "uq_dock_devices_one_live_per_dock",
        "dock_devices",
        ["dock_id"],
        unique=True,
        postgresql_where=sa.text(LIVE),
    )

    op.create_table(
        "device_credentials",
        sa.Column("id", GUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("device_id", GUID(), nullable=False),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("public_key_pem", sa.Text(), nullable=False),
        sa.Column(
            "algorithm", sa.String(length=32), server_default="ECDSA_P256_SHA256", nullable=False
        ),
        sa.Column("status", sa.String(length=16), server_default="ACTIVE", nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("status IN ('ACTIVE', 'REVOKED')", name="ck_device_credentials_status"),
        sa.CheckConstraint(
            "algorithm IN ('ECDSA_P256_SHA256')", name="ck_device_credentials_algorithm"
        ),
        sa.CheckConstraint(
            "(status = 'REVOKED') = (revoked_at IS NOT NULL)", name="ck_device_credentials_revoked_at"
        ),
        sa.ForeignKeyConstraint(["device_id"], ["dock_devices.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_id", name="uq_device_credentials_key_id"),
    )
    op.create_index(
        "ix_device_credentials_device_status", "device_credentials", ["device_id", "status"]
    )


def downgrade() -> None:
    op.drop_index("ix_device_credentials_device_status", table_name="device_credentials")
    op.drop_table("device_credentials")
    op.drop_index("uq_dock_devices_one_live_per_dock", table_name="dock_devices")
    op.drop_index("ix_dock_devices_dock_id", table_name="dock_devices")
    op.drop_table("dock_devices")
