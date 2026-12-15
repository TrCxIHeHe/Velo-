"""Shared helpers for the PostgreSQL integration suite.

Every test in tests/pg/ needs ``TEST_DATABASE_URL`` (an asyncpg URL to a
DISPOSABLE database: the suite drops and recreates its ``public`` schema).
Without it the tests are skipped, so the default SQLite run is unaffected.

    TEST_DATABASE_URL=postgresql+asyncpg://postgres:pw@127.0.0.1:55432/velo_test \
        pytest -m postgres
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command

PG_URL = os.environ.get("TEST_DATABASE_URL", "")
BACKEND_DIR = Path(__file__).resolve().parents[2]

requires_pg = [
    pytest.mark.postgres,
    pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL not set (PostgreSQL suite)"),
]


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["database_url"] = PG_URL
    return cfg


def upgrade(revision: str) -> None:
    command.upgrade(alembic_config(), revision)


def downgrade(revision: str) -> None:
    command.downgrade(alembic_config(), revision)


async def _execute(statements: list[tuple[str, dict]], fetch: bool) -> list[list[dict]]:
    engine = create_async_engine(PG_URL)
    results: list[list[dict]] = []
    try:
        async with engine.begin() as conn:
            for sql, params in statements:
                res = await conn.execute(text(sql), params)
                results.append([dict(r) for r in res.mappings().all()] if fetch and res.returns_rows else [])
    finally:
        await engine.dispose()
    return results


def sql(statement: str, **params) -> None:
    asyncio.run(_execute([(statement, params)], fetch=False))


def rows(statement: str, **params) -> list[dict]:
    return asyncio.run(_execute([(statement, params)], fetch=True))[0]


def scalar(statement: str, **params):
    found = rows(statement, **params)
    return next(iter(found[0].values())) if found else None


def reset_database() -> None:
    """Empty the disposable database completely (tables, backups, version)."""
    sql("DROP SCHEMA public CASCADE")
    sql("CREATE SCHEMA public")


def current_revision() -> str | None:
    if scalar("SELECT to_regclass('alembic_version')") is None:
        return None
    return scalar("SELECT version_num FROM alembic_version")
