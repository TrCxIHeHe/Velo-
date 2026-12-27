"""Verify that the configured environment is a valid Stage 1 release.

Run inside the backend container before opening traffic (cutover step 6):

    python scripts/verify_stage1_config.py
    python scripts/verify_stage1_config.py --check-db   # also the migration head

Loads the real settings (environment variables, .env and the secrets
directory). A configuration the validator refuses fails here too. Then checks
the Stage 1 release rules and prints a summary. Never prints secret values.

Exit code: 0 = Stage 1 ready, 1 = at least one FAIL.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

STAGE1_HEAD = "20261212_0003"
# 20261218_0001 (HW-H01 device registry) only adds two tables that nothing
# reads while hardware is disabled, so a Stage 1 release may run on either.
# 20261226_0001 (pilot analytics) is additive too: new tables, functions, views.
SUPPORTED_HEADS = frozenset({STAGE1_HEAD, "20261218_0001", "20261226_0001"})
DEV_KEY_IDS = {"", "dev", "ephemeral-dev"}


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    warning: bool = False  # a warning never fails the run


def evaluate(settings) -> list[Check]:
    from app.config import KNOWN_DEV_RIDE_TOKEN_SECRETS
    from app.core import capabilities

    checks = [
        Check("environment is production", settings.ENVIRONMENT == "production",
              f"ENVIRONMENT={settings.ENVIRONMENT}", warning=settings.ENVIRONMENT == "staging"),
        Check("release stage is 1", settings.RELEASE_STAGE == 1, f"RELEASE_STAGE={settings.RELEASE_STAGE}"),
        Check("payments are simulated (or disabled)", settings.PAYMENTS_PROVIDER in ("simulated", "disabled"),
              f"PAYMENTS_PROVIDER={settings.PAYMENTS_PROVIDER}"),
        Check("physical hardware is off", settings.HARDWARE_ENABLED is False,
              f"HARDWARE_ENABLED={settings.HARDWARE_ENABLED}"),
        Check("no real-payment prerequisites are implemented",
              not (capabilities.IMPLEMENTED_PREREQUISITES & capabilities.REAL_PAYMENT_PREREQUISITES),
              f"IMPLEMENTED_PREREQUISITES={sorted(capabilities.IMPLEMENTED_PREREQUISITES)}"),
        Check("hardware prerequisites are incomplete",
              bool(capabilities.missing_hardware_prerequisites()),
              f"missing={sorted(capabilities.missing_hardware_prerequisites())}"),
        Check("hardware is not release-ready", not capabilities.hardware_ready(settings), "hardware_ready()=False"),
        Check("real payments are not release-ready", not capabilities.real_payments_ready(settings),
              "real_payments_ready()=False"),
        Check("JWT key id is a real rotation id", settings.JWT_KEY_ID not in DEV_KEY_IDS,
              f"JWT_KEY_ID={settings.JWT_KEY_ID!r}"),
        Check("ride-token secret is not a known value",
              settings.RIDE_TOKEN_SECRET.get_secret_value() not in KNOWN_DEV_RIDE_TOKEN_SECRETS,
              "RIDE_TOKEN_SECRET=<hidden>"),
        Check("CORS lists exact origins", "*" not in settings.cors_origin_list and bool(settings.cors_origin_list),
              f"CORS_ORIGINS={settings.cors_origin_list}"),
    ]
    if settings.DOCK_SIMULATOR_ENABLED:
        checks.append(Check(
            "demo allowlist is set (simulator on)", bool(settings.demo_allowlist),
            f"{len(settings.demo_allowlist)} allowlisted demo user(s)",
            warning=True,
        ))
    else:
        checks.append(Check(
            "dock simulator", True,
            "DOCK_SIMULATOR_ENABLED=false: no rides can start in Stage 1 until an operator enables it",
            warning=True,
        ))
    return checks


async def migration_head(database_url: str) -> str | None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            return (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one_or_none()
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check-db", action="store_true",
                        help=f"also require a supported migration head ({', '.join(sorted(SUPPORTED_HEADS))})")
    args = parser.parse_args()

    # Importing app.config builds the settings (and runs the validator), so
    # a refused configuration surfaces here, at import time.
    try:
        import app.config as config_module
    except Exception as exc:
        if type(exc).__name__ != "ConfigurationError":
            raise
        print(f"FAIL  configuration refused by the validator: {exc}")
        print("Stage 1 configuration: NOT READY")
        return 1
    settings = config_module.settings

    checks = evaluate(settings)
    if args.check_db:
        head = asyncio.run(migration_head(settings.DATABASE_URL.get_secret_value()))
        checks.append(Check("database is at a supported migration head", head in SUPPORTED_HEADS,
                            f"alembic_version={head}"))

    failed = False
    for check in checks:
        if check.ok:
            label = "ok  "
        elif check.warning:
            label = "WARN"
        else:
            label = "FAIL"
            failed = True
        print(f"{label}  {check.name}: {check.detail}")
    print("Stage 1 configuration: " + ("NOT READY" if failed else "READY"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
