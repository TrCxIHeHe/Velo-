import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.config import settings
from app.database import Base
from app import models  # noqa: F401  registers all models on Base.metadata

config = context.config
# Target database, first match wins:
#   1. config.attributes["database_url"]  (programmatic use, e.g. the PG test suite)
#   2. `alembic -x dburl=...`             (one-off CLI use)
#   3. settings.DATABASE_URL              (normal deployments)
_database_url = (
    config.attributes.get("database_url")
    or context.get_x_argument(as_dictionary=True).get("dburl")
    or settings.DATABASE_URL.get_secret_value()
)
config.set_main_option("sqlalchemy.url", _database_url.replace("%", "%%"))
if config.config_file_name is not None:
    # Keep application loggers enabled when migrations run in-process (tests).
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def do_run_migrations(connection):
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online():
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


asyncio.run(run_migrations_online())
