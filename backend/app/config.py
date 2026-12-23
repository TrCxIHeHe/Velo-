"""Application settings.

SECURITY MODEL (Stage 1, S-H01/S-H02/S-H03)
--------------------------------------------
* No key material or known secret lives in source. JWT keys come from env
  (``JWT_PRIVATE_KEY`` / ``JWT_PUBLIC_KEY``) or mounted secret files
  (``JWT_PRIVATE_KEY_FILE`` / ``JWT_PUBLIC_KEY_FILE``).
* ``development`` and ``test`` without keys get an *ephemeral* in-memory
  RSA key pair (tokens die with the process) — never a committed one.
* ``staging`` and ``production`` fail closed: startup raises if any
  required secret is missing, weak, a known development value, or if the
  key pair does not match.
* Real capabilities (physical hardware, real-money payments) are gated on
  implemented prerequisites recorded in ``app/core/capabilities.py`` plus a
  release approval — never on ``RELEASE_STAGE`` or credentials alone.
* Secret-bearing fields are ``SecretStr``: ``repr``, ``str``, ``model_dump``
  and logs show ``**********``. Read a value only at its point of use with
  ``.get_secret_value()``.

Every variable is documented in docs/deployment/environment.md.
"""
import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.capabilities import hardware_ready, missing_hardware_prerequisites, real_payments_ready

Environment = Literal["development", "test", "staging", "production"]

logger = logging.getLogger(__name__)

# Values that are public knowledge (committed to this repository at some
# point) and must therefore never be accepted outside development/test.
KNOWN_DEV_RIDE_TOKEN_SECRETS = frozenset(
    {
        "dev_ride_secret_change_before_deploy",
        "test_ride_secret",
        # Fallback in backend/docker/docker-compose.yml (development only).
        "dev-only-ride-token-secret-not-for-deployment",
    }
)
DEFAULT_DATABASE_URL = "postgresql+asyncpg://postgres:postgres@localhost:5432/scooter_db"
DEFAULT_REDIS_URL = "redis://localhost:6379/0"
MIN_RIDE_TOKEN_SECRET_BYTES = 32


class ConfigurationError(RuntimeError):
    """Raised at startup when configuration is unsafe for the environment."""


class Settings(BaseSettings):
    # SETTINGS_SECRETS_DIR (e.g. /run/secrets in the production compose file)
    # lets each field be read from a file named after it, e.g.
    # /run/secrets/database_url. Precedence: init > env > .env > secrets dir.
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        secrets_dir=os.environ.get("SETTINGS_SECRETS_DIR") or None,
    )

    ENVIRONMENT: Environment = "development"
    API_V1_PREFIX: str = "/api/v1"

    # URLs carry credentials, so they are secrets too.
    DATABASE_URL: SecretStr = SecretStr(DEFAULT_DATABASE_URL)
    REDIS_URL: SecretStr = SecretStr(DEFAULT_REDIS_URL)

    # ── Access tokens (RS256) ────────────────────────────────────────────────
    JWT_ALGORITHM: Literal["RS256"] = "RS256"
    JWT_PRIVATE_KEY: SecretStr = SecretStr("")
    # Public by nature; a plain string.
    JWT_PUBLIC_KEY: str = ""
    JWT_PRIVATE_KEY_FILE: str = ""
    JWT_PUBLIC_KEY_FILE: str = ""
    # Identifies the signing key in the JWT header; tokens with any other kid
    # are rejected. Change it on every rotation.
    JWT_KEY_ID: str = ""
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30
    # Same-device refresh replays within this many seconds of a successful
    # rotation are rejected WITHOUT revoking the family (concurrent-client
    # tolerance). A token can still only ever rotate once. 0 disables.
    REFRESH_REUSE_GRACE_SECONDS: int = Field(10, ge=0, le=60)

    FIREBASE_PROJECT_ID: str = "your-project-id"
    FIREBASE_SERVICE_ACCOUNT_PATH: str = "./firebase-service-account.json"

    WALLET_DEFAULT_CURRENCY: str = "INR"
    # Rupees; converted to paise exactly at use sites.
    WALLET_MIN_RIDE_BALANCE: int = 20

    # ── Ride token (QR) ──────────────────────────────────────────────────────
    RIDE_TOKEN_SECRET: SecretStr = SecretStr("")
    RIDE_TOKEN_ALGORITHM: Literal["HS256"] = "HS256"
    # 60 s accounts for ESP32 WiFi reconnect (5–15 s) + OV2640 dummy-frame
    # flush (~0.5 s) + HTTP round-trip (~2 s).
    RIDE_TOKEN_TTL_SECONDS: int = 60
    VEHICLE_BATTERY_MIN_THRESHOLD: int = 20

    PRICING_STRATEGY: str = "fixed_dock_pair"

    # Comma-separated exact origins. "*" is accepted only in development/test.
    CORS_ORIGINS: str = "*"

    # ── Release capabilities ─────────────────────────────────────────────────
    RELEASE_STAGE: int = Field(1, ge=1, le=3)
    PAYMENTS_PROVIDER: Literal["disabled", "simulated", "razorpay"] = "simulated"
    HARDWARE_ENABLED: bool = False
    HARDWARE_RELEASE_APPROVAL_ID: str = ""
    REAL_PAYMENT_RELEASE_APPROVAL_ID: str = ""

    # ── Dock devices (Stage 2, HW-H01/HW-H03) ────────────────────────────────
    # Accepted |server time - X-Velo-Timestamp|. Nonces are remembered for
    # twice this window (plus a margin), so a replay is refused for as long
    # as its timestamp could still be accepted.
    DEVICE_AUTH_MAX_SKEW_SECONDS: int = Field(120, ge=10, le=600)
    # Per-device, per-route fixed-window limit (all environments).
    DEVICE_RATE_LIMIT_PER_MINUTE: int = Field(30, ge=1, le=600)
    # Hard upper bound for one scan image (checked against Content-Length
    # before the body is read). The S3 firmware buffer is 200 KiB.
    DOCK_SCAN_MAX_IMAGE_BYTES: int = Field(200 * 1024, ge=16 * 1024, le=1024 * 1024)

    # Owner-only simulated unlock of demo-dock rides (no physical unlock).
    DOCK_SIMULATOR_ENABLED: bool = False
    # Comma-separated user UUIDs and/or E.164 phone numbers permitted to use
    # simulation features in production. Ignored outside production.
    DEMO_USER_ALLOWLIST: str = ""
    SIMULATED_PAYMENT_MAX_ORDER_PAISE: int = Field(100_000, gt=0)
    SIMULATED_PAYMENT_DAILY_CAP_PAISE: int = Field(500_000, gt=0)
    SIMULATED_ORDER_TTL_MINUTES: int = Field(15, gt=0, le=1440)

    # ── Razorpay (retained for Stage 3; cannot be enabled in this release) ──
    RAZORPAY_KEY_ID: str = ""  # public identifier, not a secret
    RAZORPAY_KEY_SECRET: SecretStr = SecretStr("")
    RAZORPAY_WEBHOOK_SECRET: SecretStr = SecretStr("")

    FCM_ENABLED: bool = True

    # ── Derived helpers ──────────────────────────────────────────────────────
    @property
    def is_strict(self) -> bool:
        """staging/production: every fail-closed rule applies."""
        return self.ENVIRONMENT in ("staging", "production")

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def demo_allowlist(self) -> frozenset[str]:
        return frozenset(v.strip() for v in self.DEMO_USER_ALLOWLIST.split(",") if v.strip())

    def capability_summary(self) -> dict:
        """Non-secret summary, safe to log."""
        return {
            "environment": self.ENVIRONMENT,
            "release_stage": self.RELEASE_STAGE,
            "payments_provider": self.PAYMENTS_PROVIDER,
            "hardware_enabled": self.HARDWARE_ENABLED,
            "dock_simulator_enabled": self.DOCK_SIMULATOR_ENABLED,
            "demo_allowlist_size": len(self.demo_allowlist),
            "jwt_key_id": self.JWT_KEY_ID,
            "cors_origins": self.cors_origin_list,
        }

    # ── Validation ───────────────────────────────────────────────────────────
    @model_validator(mode="after")
    def _validate(self) -> "Settings":
        self._load_key_files()
        self._ensure_jwt_keys()
        self._ensure_ride_secret()
        if self.is_strict:
            self._validate_strict()
        self._validate_capabilities()
        return self

    def _load_key_files(self) -> None:
        for field, file_field in (
            ("JWT_PRIVATE_KEY", "JWT_PRIVATE_KEY_FILE"),
            ("JWT_PUBLIC_KEY", "JWT_PUBLIC_KEY_FILE"),
        ):
            path = getattr(self, file_field)
            if not path:
                continue
            if _plain(getattr(self, field)):
                raise ConfigurationError(f"Set either {field} or {file_field}, not both.")
            try:
                text = Path(path).read_text(encoding="utf-8")
            except OSError as exc:
                raise ConfigurationError(f"{file_field} could not be read.") from exc
            setattr(self, field, SecretStr(text) if field == "JWT_PRIVATE_KEY" else text)

    def _ensure_jwt_keys(self) -> None:
        private_pem = self.JWT_PRIVATE_KEY.get_secret_value()
        if not private_pem and not self.JWT_PUBLIC_KEY:
            if self.is_strict:
                raise ConfigurationError(
                    "JWT_PRIVATE_KEY and JWT_PUBLIC_KEY (or *_FILE) are required in "
                    f"{self.ENVIRONMENT}."
                )
            private_pem, public_pem = _generate_ephemeral_rsa_pair()
            self.JWT_PRIVATE_KEY, self.JWT_PUBLIC_KEY = SecretStr(private_pem), public_pem
            if not self.JWT_KEY_ID:
                self.JWT_KEY_ID = "ephemeral-dev"
            # Key material is never logged; only the fact and the key id.
            logger.warning(
                "JWT_PRIVATE_KEY/JWT_PUBLIC_KEY are not set (ENVIRONMENT=%s): generated a "
                "TEMPORARY in-memory RSA key pair (kid=%s). It exists only in this process, "
                "is regenerated on every restart, and every access token it signed becomes "
                "invalid then. Configure keys (or *_FILE) for a stable setup; staging and "
                "production refuse to start without them.",
                self.ENVIRONMENT,
                self.JWT_KEY_ID,
            )
            return
        if not (private_pem and self.JWT_PUBLIC_KEY):
            raise ConfigurationError("JWT_PRIVATE_KEY and JWT_PUBLIC_KEY must be set together.")
        _assert_matching_rsa_pair(private_pem, self.JWT_PUBLIC_KEY)
        if not self.JWT_KEY_ID:
            if self.is_strict:
                raise ConfigurationError("JWT_KEY_ID is required in staging/production.")
            self.JWT_KEY_ID = "dev"

    def _ensure_ride_secret(self) -> None:
        if self.RIDE_TOKEN_SECRET.get_secret_value():
            return
        if self.is_strict:
            raise ConfigurationError("RIDE_TOKEN_SECRET is required in staging/production.")
        import secrets

        # Ephemeral per-process secret for dev/test; never a known value.
        self.RIDE_TOKEN_SECRET = SecretStr(secrets.token_urlsafe(48))

    def _validate_strict(self) -> None:
        errors: list[str] = []
        secret = self.RIDE_TOKEN_SECRET.get_secret_value()
        if secret in KNOWN_DEV_RIDE_TOKEN_SECRETS:
            errors.append("RIDE_TOKEN_SECRET is a known development value.")
        elif len(secret.encode()) < MIN_RIDE_TOKEN_SECRET_BYTES:
            errors.append(f"RIDE_TOKEN_SECRET must be at least {MIN_RIDE_TOKEN_SECRET_BYTES} bytes.")
        database_url = self.DATABASE_URL.get_secret_value()
        if database_url == DEFAULT_DATABASE_URL or ":postgres@" in database_url:
            errors.append("DATABASE_URL uses development defaults/credentials.")
        redis_url = self.REDIS_URL.get_secret_value()
        if redis_url == DEFAULT_REDIS_URL or "@" not in redis_url:
            errors.append("REDIS_URL must be explicit and include credentials (Redis ACL/password).")
        origins = self.cors_origin_list
        if not origins or "*" in origins:
            errors.append("CORS_ORIGINS must list exact origins (no '*').")
        if self.FIREBASE_PROJECT_ID == "your-project-id":
            errors.append("FIREBASE_PROJECT_ID is a placeholder.")
        if not Path(self.FIREBASE_SERVICE_ACCOUNT_PATH).is_file():
            errors.append("FIREBASE_SERVICE_ACCOUNT_PATH does not point to a file.")
        if errors:
            raise ConfigurationError("Unsafe configuration: " + " ".join(errors))

    def _validate_capabilities(self) -> None:
        # Real-money settlement: needs implemented prerequisites + approval +
        # stage, in EVERY environment. Never enabled by keys alone.
        if self.PAYMENTS_PROVIDER == "razorpay":
            if not real_payments_ready(self):
                raise ConfigurationError(
                    "PAYMENTS_PROVIDER=razorpay requires the real-payment prerequisites "
                    "(order persistence, reconciliation, webhook verification, duplicate-event "
                    "handling, PostgreSQL tests), RELEASE_STAGE>=3 and "
                    "REAL_PAYMENT_RELEASE_APPROVAL_ID. They are not met in this release."
                )
            if not (
                self.RAZORPAY_KEY_ID
                and self.RAZORPAY_KEY_SECRET.get_secret_value()
                and self.RAZORPAY_WEBHOOK_SECRET.get_secret_value()
            ):
                raise ConfigurationError("PAYMENTS_PROVIDER=razorpay requires all Razorpay keys.")
        # Physical hardware: staging/production need implemented device
        # authentication + approval + stage. development/test may enable it
        # only so the existing hardware-path tests keep running.
        if self.HARDWARE_ENABLED and self.is_strict and not hardware_ready(self):
            missing = ", ".join(sorted(missing_hardware_prerequisites())) or "none"
            raise ConfigurationError(
                "HARDWARE_ENABLED requires every hardware prerequisite (missing: "
                f"{missing}), RELEASE_STAGE>=2 and HARDWARE_RELEASE_APPROVAL_ID. "
                "They are not met in this release."
            )
        if self.SIMULATED_PAYMENT_DAILY_CAP_PAISE < self.SIMULATED_PAYMENT_MAX_ORDER_PAISE:
            raise ConfigurationError(
                "SIMULATED_PAYMENT_DAILY_CAP_PAISE must be >= SIMULATED_PAYMENT_MAX_ORDER_PAISE."
            )


def _plain(value: SecretStr | str) -> str:
    return value.get_secret_value() if isinstance(value, SecretStr) else value


def _generate_ephemeral_rsa_pair() -> tuple[str, str]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


def _assert_matching_rsa_pair(private_pem: str, public_pem: str) -> None:
    """Startup check: both keys parse, are RSA, and belong together.

    Error messages never include key material.
    """
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    try:
        private_key = serialization.load_pem_private_key(private_pem.encode(), password=None)
        public_key = serialization.load_pem_public_key(public_pem.encode())
    except (ValueError, TypeError) as exc:
        raise ConfigurationError("JWT key material is malformed.") from exc
    if not isinstance(private_key, rsa.RSAPrivateKey) or not isinstance(public_key, rsa.RSAPublicKey):
        raise ConfigurationError("JWT keys must be RSA keys.")
    if private_key.key_size < 2048:
        raise ConfigurationError("JWT RSA key must be at least 2048 bits.")
    if private_key.public_key().public_numbers() != public_key.public_numbers():
        raise ConfigurationError("JWT_PRIVATE_KEY and JWT_PUBLIC_KEY do not match.")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
