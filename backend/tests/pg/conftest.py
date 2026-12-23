"""Fixtures for application-level PostgreSQL tests (schema = alembic head)."""
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests.pg.pg_support import PG_URL, reset_database, upgrade


@pytest.fixture(scope="module")
def pg_schema():
    """Fresh database migrated to head, once per module."""
    if not PG_URL:
        pytest.skip("TEST_DATABASE_URL not set (PostgreSQL suite)")
    reset_database()
    upgrade("head")
    yield


@pytest_asyncio.fixture
async def pg_factory(pg_schema):
    """Session factory on the migrated database; every table emptied first."""
    engine = create_async_engine(PG_URL, pool_size=10)
    async with engine.begin() as conn:
        tables = (await conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
            "AND tablename <> 'alembic_version' AND tablename NOT LIKE 'legacy_backup_%'"
        ))).scalars().all()
        await conn.execute(text("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " CASCADE"))
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def pg_user(pg_factory):
    """A committed user row (foreign keys are enforced on PostgreSQL)."""
    from app.models import User

    async def make(phone: str | None = None) -> User:
        async with pg_factory() as s:
            user = User(id=uuid.uuid4(), firebase_uid=f"fb-{uuid.uuid4()}",
                        phone_number=phone or f"+91{uuid.uuid4().int % 10**10:010d}")
            s.add(user)
            await s.commit()
            return user

    return make
