"""S-H01/S-H02/S-H03: production configuration fails closed; capabilities
are gated on implemented prerequisites, never on stage or keys alone."""
import logging

import pytest

from app import config
from app.config import ConfigurationError, Settings, _generate_ephemeral_rsa_pair
from app.core import capabilities

STRONG_SECRET = "s" * 48

# Set process-wide by tests/conftest.py; every Settings() built here must see
# only the values each test passes explicitly.
_CONFTEST_ENV = (
    "ENVIRONMENT", "JWT_PRIVATE_KEY", "JWT_PUBLIC_KEY", "JWT_KEY_ID", "RIDE_TOKEN_SECRET",
    "RELEASE_STAGE", "PAYMENTS_PROVIDER", "HARDWARE_ENABLED", "DOCK_SIMULATOR_ENABLED",
)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in _CONFTEST_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="module")
def keypair():
    return _generate_ephemeral_rsa_pair()


@pytest.fixture
def firebase_file(tmp_path):
    f = tmp_path / "sa.json"
    f.write_text("{}")
    return str(f)


@pytest.fixture
def prod_env(keypair, firebase_file):
    """A complete, valid production configuration (no .env file)."""
    private_pem, public_pem = keypair
    return {
        "_env_file": None,
        "ENVIRONMENT": "production",
        "DATABASE_URL": "postgresql+asyncpg://velo:longpassword@postgres:5432/velo",
        "REDIS_URL": "redis://:longpassword@redis:6379/0",
        "JWT_PRIVATE_KEY": private_pem,
        "JWT_PUBLIC_KEY": public_pem,
        "JWT_KEY_ID": "2026-12-k1",
        "RIDE_TOKEN_SECRET": STRONG_SECRET,
        "CORS_ORIGINS": "https://app.example.com",
        "FIREBASE_PROJECT_ID": "velo-prod",
        "FIREBASE_SERVICE_ACCOUNT_PATH": firebase_file,
    }


def build(**kwargs) -> Settings:
    return Settings(**kwargs)


class TestStrictEnvironments:
    def test_complete_production_config_starts(self, prod_env):
        s = build(**prod_env)
        assert s.PAYMENTS_PROVIDER == "simulated"
        assert s.HARDWARE_ENABLED is False
        assert s.RAZORPAY_KEY_ID == ""  # Stage 1 needs no Razorpay secrets

    def test_staging_is_also_strict(self, prod_env):
        build(**{**prod_env, "ENVIRONMENT": "staging"})
        with pytest.raises(ConfigurationError):
            build(**{**prod_env, "ENVIRONMENT": "staging", "JWT_PRIVATE_KEY": "", "JWT_PUBLIC_KEY": ""})

    @pytest.mark.parametrize("missing", ["JWT_PRIVATE_KEY", "JWT_PUBLIC_KEY"])
    def test_missing_jwt_key_fails(self, prod_env, missing):
        with pytest.raises(ConfigurationError):
            build(**{**prod_env, missing: ""})

    def test_no_jwt_keys_fails_in_production(self, prod_env):
        with pytest.raises(ConfigurationError, match="required"):
            build(**{**prod_env, "JWT_PRIVATE_KEY": "", "JWT_PUBLIC_KEY": ""})

    def test_malformed_key_fails(self, prod_env):
        with pytest.raises(ConfigurationError, match="malformed"):
            build(**{**prod_env, "JWT_PRIVATE_KEY": "-----BEGIN PRIVATE KEY-----\nnope\n-----END PRIVATE KEY-----"})

    def test_mismatched_keys_fail(self, prod_env):
        _, other_public = _generate_ephemeral_rsa_pair()
        with pytest.raises(ConfigurationError, match="do not match"):
            build(**{**prod_env, "JWT_PUBLIC_KEY": other_public})

    def test_missing_key_id_fails(self, prod_env):
        with pytest.raises(ConfigurationError, match="JWT_KEY_ID"):
            build(**{**prod_env, "JWT_KEY_ID": ""})

    def test_error_never_contains_key_material(self, prod_env, keypair):
        _, other_public = _generate_ephemeral_rsa_pair()
        with pytest.raises(ConfigurationError) as info:
            build(**{**prod_env, "JWT_PUBLIC_KEY": other_public})
        assert "BEGIN" not in str(info.value)

    def test_key_files_are_supported(self, prod_env, keypair, tmp_path):
        priv, pub = tmp_path / "k.pem", tmp_path / "k.pub"
        priv.write_text(keypair[0])
        pub.write_text(keypair[1])
        env = {**prod_env, "JWT_PRIVATE_KEY": "", "JWT_PUBLIC_KEY": "",
               "JWT_PRIVATE_KEY_FILE": str(priv), "JWT_PUBLIC_KEY_FILE": str(pub)}
        assert build(**env).JWT_PUBLIC_KEY == keypair[1]

    @pytest.mark.parametrize("secret", ["", "dev_ride_secret_change_before_deploy", "short"])
    def test_weak_or_known_ride_secret_fails(self, prod_env, secret):
        with pytest.raises(ConfigurationError):
            build(**{**prod_env, "RIDE_TOKEN_SECRET": secret})

    @pytest.mark.parametrize("origins", ["*", "", "https://a.example.com,*"])
    def test_wildcard_cors_fails(self, prod_env, origins):
        with pytest.raises(ConfigurationError, match="CORS"):
            build(**{**prod_env, "CORS_ORIGINS": origins})

    def test_default_database_credentials_fail(self, prod_env):
        with pytest.raises(ConfigurationError, match="DATABASE_URL"):
            build(**{**prod_env, "DATABASE_URL": "postgresql+asyncpg://postgres:postgres@db:5432/x"})

    def test_redis_without_credentials_fails(self, prod_env):
        with pytest.raises(ConfigurationError, match="REDIS_URL"):
            build(**{**prod_env, "REDIS_URL": "redis://redis:6379/0"})

    def test_missing_firebase_file_fails(self, prod_env, tmp_path):
        with pytest.raises(ConfigurationError, match="FIREBASE"):
            build(**{**prod_env, "FIREBASE_SERVICE_ACCOUNT_PATH": str(tmp_path / "missing.json")})

    def test_repr_hides_secrets(self, prod_env):
        text = repr(build(**prod_env))
        for value in (STRONG_SECRET, "longpassword", "BEGIN PRIVATE KEY"):
            assert value not in text

    def test_serialisation_hides_secrets(self, prod_env):
        s = build(**prod_env)
        dumped = str(s.model_dump()) + s.model_dump_json() + str(s.RIDE_TOKEN_SECRET)
        for value in (STRONG_SECRET, "longpassword", "BEGIN PRIVATE KEY"):
            assert value not in dumped

    def test_secrets_can_come_from_a_secrets_directory(self, prod_env, keypair, tmp_path):
        """Production compose mounts each secret as /run/secrets/<field name>."""
        secrets_dir = tmp_path / "run-secrets"
        secrets_dir.mkdir()
        files = {
            "database_url": "postgresql+asyncpg://velo:filepassword@postgres:5432/velo",
            "redis_url": "redis://:filepassword@redis:6379/0",
            "ride_token_secret": STRONG_SECRET,
            "jwt_private_key": keypair[0],
            "jwt_public_key": keypair[1],
        }
        for name, value in files.items():
            (secrets_dir / name).write_text(value + "\n")  # trailing newline is stripped
        env = {k: v for k, v in prod_env.items() if k not in {
            "DATABASE_URL", "REDIS_URL", "RIDE_TOKEN_SECRET", "JWT_PRIVATE_KEY", "JWT_PUBLIC_KEY"}}
        s = Settings(**env, _secrets_dir=str(secrets_dir))
        assert s.DATABASE_URL.get_secret_value() == files["database_url"]
        assert s.REDIS_URL.get_secret_value() == files["redis_url"]
        assert s.RIDE_TOKEN_SECRET.get_secret_value() == STRONG_SECRET
        assert s.JWT_PUBLIC_KEY.strip() == keypair[1].strip()

    def test_capability_summary_has_no_secrets(self, prod_env):
        summary = str(build(**prod_env).capability_summary())
        assert STRONG_SECRET not in summary and "BEGIN" not in summary


class TestDevelopment:
    def test_dev_without_keys_gets_ephemeral_pair(self):
        a = build(_env_file=None, ENVIRONMENT="development")
        b = build(_env_file=None, ENVIRONMENT="development")
        assert a.JWT_PRIVATE_KEY.get_secret_value() and a.JWT_PUBLIC_KEY
        assert a.JWT_PUBLIC_KEY != b.JWT_PUBLIC_KEY  # never a fixed/committed pair
        ride_secret = a.RIDE_TOKEN_SECRET.get_secret_value()
        assert ride_secret != b.RIDE_TOKEN_SECRET.get_secret_value()
        assert ride_secret not in config.KNOWN_DEV_RIDE_TOKEN_SECRETS
        assert len(ride_secret.encode()) >= config.MIN_RIDE_TOKEN_SECRET_BYTES

    @pytest.mark.parametrize("environment", ["development", "test"])
    def test_ephemeral_keys_emit_warning_without_key_material(self, caplog, environment):
        with caplog.at_level(logging.WARNING, logger="app.config"):
            s = build(_env_file=None, ENVIRONMENT=environment)
        warnings = [r for r in caplog.records if r.name == "app.config" and r.levelno == logging.WARNING]
        assert len(warnings) == 1
        message = warnings[0].getMessage()
        assert "TEMPORARY in-memory" in message and "regenerated on every restart" in message
        private_pem = s.JWT_PRIVATE_KEY.get_secret_value()
        for leaked in ("BEGIN", private_pem, s.JWT_PUBLIC_KEY, s.RIDE_TOKEN_SECRET.get_secret_value()):
            assert leaked not in caplog.text

    @pytest.mark.parametrize("environment", ["development", "test", "production"])
    def test_configured_keys_emit_no_ephemeral_warning(self, caplog, prod_env, keypair, environment):
        with caplog.at_level(logging.WARNING, logger="app.config"):
            build(**{**prod_env, "ENVIRONMENT": environment})
        assert "TEMPORARY" not in caplog.text

    def test_dev_with_only_one_key_fails(self, keypair):
        with pytest.raises(ConfigurationError):
            build(_env_file=None, ENVIRONMENT="development", JWT_PRIVATE_KEY=keypair[0])

    def test_dev_wildcard_cors_allowed(self):
        assert build(_env_file=None, ENVIRONMENT="development").cors_origin_list == ["*"]


class TestCapabilityGates:
    """Stage number + credentials never enable real capabilities."""

    def test_no_real_payment_prerequisite_and_hardware_still_incomplete(self):
        assert not capabilities.IMPLEMENTED_PREREQUISITES & capabilities.REAL_PAYMENT_PREREQUISITES
        assert capabilities.missing_hardware_prerequisites() == {"firmware_integration_tests"}

    def test_hardware_refusal_names_the_missing_prerequisite(self, prod_env):
        env = {**prod_env, "RELEASE_STAGE": 2, "HARDWARE_ENABLED": True,
               "HARDWARE_RELEASE_APPROVAL_ID": "CAB-1"}
        with pytest.raises(ConfigurationError, match="firmware_integration_tests"):
            build(**env)

    @pytest.mark.parametrize("environment", ["development", "test", "staging", "production"])
    @pytest.mark.parametrize("stage", [1, 2, 3])
    @pytest.mark.parametrize("key_prefix", ["rzp_test_", "rzp_live_"])
    def test_razorpay_rejected_everywhere_while_prerequisites_missing(
        self, prod_env, environment, stage, key_prefix
    ):
        env = {
            **prod_env,
            "ENVIRONMENT": environment,
            "RELEASE_STAGE": stage,
            "PAYMENTS_PROVIDER": "razorpay",
            "RAZORPAY_KEY_ID": key_prefix + "x",
            "RAZORPAY_KEY_SECRET": "y",
            "RAZORPAY_WEBHOOK_SECRET": "z",
            "REAL_PAYMENT_RELEASE_APPROVAL_ID": "CAB-123",
        }
        with pytest.raises(ConfigurationError, match="razorpay"):
            build(**env)

    @pytest.mark.parametrize("environment", ["staging", "production"])
    @pytest.mark.parametrize("stage", [1, 2, 3])
    def test_hardware_rejected_in_strict_envs_while_prerequisites_missing(self, prod_env, environment, stage):
        env = {**prod_env, "ENVIRONMENT": environment, "RELEASE_STAGE": stage,
               "HARDWARE_ENABLED": True, "HARDWARE_RELEASE_APPROVAL_ID": "CAB-1"}
        with pytest.raises(ConfigurationError, match="HARDWARE_ENABLED"):
            build(**env)

    @pytest.mark.parametrize("environment", ["development", "test"])
    def test_hardware_allowed_only_for_dev_test(self, environment):
        assert build(_env_file=None, ENVIRONMENT=environment, HARDWARE_ENABLED=True).HARDWARE_ENABLED

    def test_readiness_requires_prerequisites_stage_and_approval(self, prod_env, monkeypatch):
        s = build(**prod_env)
        everything = capabilities.HARDWARE_PREREQUISITES | capabilities.REAL_PAYMENT_PREREQUISITES
        monkeypatch.setattr(capabilities, "IMPLEMENTED_PREREQUISITES", everything)
        s.RELEASE_STAGE = 3
        assert not capabilities.hardware_ready(s)  # no approval id
        assert not capabilities.real_payments_ready(s)
        s.HARDWARE_RELEASE_APPROVAL_ID = "HW-1"
        s.REAL_PAYMENT_RELEASE_APPROVAL_ID = "PAY-1"
        assert capabilities.hardware_ready(s) and capabilities.real_payments_ready(s)
        s.RELEASE_STAGE = 1
        assert not capabilities.hardware_ready(s) and not capabilities.real_payments_ready(s)

    def test_daily_cap_must_cover_one_order(self):
        with pytest.raises(ConfigurationError):
            build(_env_file=None, SIMULATED_PAYMENT_MAX_ORDER_PAISE=1000, SIMULATED_PAYMENT_DAILY_CAP_PAISE=999)

