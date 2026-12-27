"""Stage 2 migration 20261218_0001 (HW-H01 device registry) on real PostgreSQL.

Covers: upgrade from the Stage 1 head with existing data; the partial
UNIQUE index (one non-revoked device per dock); CHECK constraints; FK
RESTRICT; downgrade -> upgrade round trip; model/migration agreement.
"""
import uuid

import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError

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

STAGE1_HEAD = "20261212_0003"
DEVICES = "20261218_0001"


@pytest.fixture(autouse=True)
def fresh_database():
    reset_database()
    yield


def _dock() -> str:
    dock_id = str(uuid.uuid4())
    sql("INSERT INTO docks (id, name, location_lat, location_lng, total_slots) "
        "VALUES (:id, 'D', 12.9, 77.5, 2)", id=dock_id)
    return dock_id


def _device(dock_id: str, status: str = "ACTIVE") -> str:
    device_id = str(uuid.uuid4())
    sql("INSERT INTO dock_devices (id, dock_id, name, status) VALUES (:id, :d, 'gw', :s)",
        id=device_id, d=dock_id, s=status)
    return device_id


def _credential(device_id: str, status: str = "ACTIVE", revoked: bool = False) -> None:
    sql("INSERT INTO device_credentials (device_id, key_id, public_key_pem, status, revoked_at) "
        "VALUES (:d, :k, 'pem', :s, CASE WHEN :r THEN now() ELSE NULL END)",
        d=device_id, k=uuid.uuid4().hex * 2, s=status, r=revoked)


def test_upgrade_from_stage1_head_keeps_data_and_round_trips():
    upgrade(STAGE1_HEAD)
    dock_id = _dock()
    upgrade(DEVICES)
    assert current_revision() == DEVICES
    assert scalar("SELECT count(*) FROM docks WHERE id = :id", id=dock_id) == 1

    device_id = _device(dock_id)
    _credential(device_id)

    downgrade(STAGE1_HEAD)
    assert scalar("SELECT to_regclass('dock_devices')") is None
    assert scalar("SELECT to_regclass('device_credentials')") is None
    assert scalar("SELECT count(*) FROM docks WHERE id = :id", id=dock_id) == 1
    upgrade(DEVICES)
    assert current_revision() == DEVICES


def test_one_live_device_per_dock():
    upgrade("head")
    dock_id = _dock()
    _device(dock_id, "REVOKED")
    _device(dock_id, "REVOKED")  # any number of revoked devices
    _device(dock_id, "PENDING")
    with pytest.raises(IntegrityError):
        _device(dock_id, "ACTIVE")
    other = _dock()
    _device(other, "INACTIVE")
    with pytest.raises(IntegrityError):
        _device(other, "PENDING")


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO dock_devices (dock_id, name, status) VALUES (:dock, 'x', 'BROKEN')",
        "INSERT INTO dock_devices (dock_id, name) VALUES (gen_random_uuid(), 'x')",  # FK
    ],
    ids=["status-check", "dock-fk"],
)
def test_device_constraints(statement):
    upgrade("head")
    with pytest.raises((IntegrityError, DBAPIError)):
        sql(statement, dock=_dock())


def test_credential_constraints_and_unique_key_id():
    upgrade("head")
    device_id = _device(_dock())
    with pytest.raises(IntegrityError):  # REVOKED without revoked_at
        _credential(device_id, status="REVOKED", revoked=False)
    with pytest.raises(IntegrityError):  # ACTIVE with revoked_at
        _credential(device_id, status="ACTIVE", revoked=True)
    with pytest.raises(IntegrityError):
        sql("INSERT INTO device_credentials (device_id, key_id, public_key_pem, algorithm) "
            "VALUES (:d, 'k1', 'pem', 'RSA')", d=device_id)
    sql("INSERT INTO device_credentials (device_id, key_id, public_key_pem) VALUES (:d, 'dup', 'p')",
        d=device_id)
    with pytest.raises(IntegrityError):
        sql("INSERT INTO device_credentials (device_id, key_id, public_key_pem) "
            "VALUES (:d, 'dup', 'p')", d=device_id)


def test_device_with_credentials_cannot_be_deleted():
    upgrade("head")
    device_id = _device(_dock())
    _credential(device_id)
    with pytest.raises(IntegrityError):
        sql("DELETE FROM dock_devices WHERE id = :id", id=device_id)


def test_migration_matches_models():
    """Every index/constraint the models declare exists under the same name."""
    from app.models.device import DeviceCredential, DockDevice

    upgrade("head")
    for model in (DockDevice, DeviceCredential):
        table = model.__table__
        names = {
            r["indexname"] for r in rows(
                "SELECT indexname FROM pg_indexes WHERE tablename = :t", t=table.name)
        } | {
            r["conname"] for r in rows(
                "SELECT conname FROM pg_constraint WHERE conrelid = to_regclass(:t)", t=table.name)
        }
        declared = {i.name for i in table.indexes} | {
            c.name for c in table.constraints if c.name is not None
        }
        assert declared <= names, declared - names
        columns = {r["column_name"] for r in rows(
            "SELECT column_name FROM information_schema.columns WHERE table_name = :t", t=table.name)}
        assert columns == set(table.columns.keys())
