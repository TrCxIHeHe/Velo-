"""verify_stage1_config.py: fails on development defaults, passes on a
complete Stage 1 production configuration."""
import os
import subprocess
import sys
from pathlib import Path

from app.config import Settings, _generate_ephemeral_rsa_pair
from scripts.verify_stage1_config import evaluate

BACKEND = Path(__file__).resolve().parents[2]


def _prod(tmp_path) -> dict:
    private_pem, public_pem = _generate_ephemeral_rsa_pair()
    firebase = tmp_path / "sa.json"
    firebase.write_text("{}")
    return {
        "_env_file": None, "ENVIRONMENT": "production",
        "DATABASE_URL": "postgresql+asyncpg://velo:longpassword@postgres:5432/velo",
        "REDIS_URL": "redis://:longpassword@redis:6379/0",
        "JWT_PRIVATE_KEY": private_pem, "JWT_PUBLIC_KEY": public_pem, "JWT_KEY_ID": "2026-12-k1",
        "RIDE_TOKEN_SECRET": "s" * 48, "CORS_ORIGINS": "https://app.example.com",
        "FIREBASE_PROJECT_ID": "velo-prod", "FIREBASE_SERVICE_ACCOUNT_PATH": str(firebase),
        "DOCK_SIMULATOR_ENABLED": True, "DEMO_USER_ALLOWLIST": "+911234567890",
    }


def test_complete_stage1_production_config_passes(tmp_path):
    checks = evaluate(Settings(**_prod(tmp_path)))
    assert all(c.ok for c in checks), [c for c in checks if not c.ok]


def test_development_values_fail(tmp_path, monkeypatch):
    for name in ("JWT_PRIVATE_KEY", "JWT_PUBLIC_KEY", "JWT_KEY_ID", "RIDE_TOKEN_SECRET", "ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    checks = {c.name: c for c in evaluate(Settings(_env_file=None, ENVIRONMENT="development"))}
    assert not checks["environment is production"].ok
    assert not checks["JWT key id is a real rotation id"].ok  # ephemeral-dev
    assert not checks["CORS lists exact origins"].ok


def test_cli_refuses_production_with_development_defaults(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JWT_", "RIDE_TOKEN"))}
    env |= {"ENVIRONMENT": "production", "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(
        [sys.executable, "scripts/verify_stage1_config.py"], cwd=BACKEND,
        env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode != 0
    assert "FAIL  configuration refused by the validator" in result.stdout
    assert "NOT READY" in result.stdout and "Traceback" not in result.stderr
