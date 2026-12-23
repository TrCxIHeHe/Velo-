"""Development-only scripts refuse to run in staging/production."""
import pytest

from app.config import settings
from scripts._dev_only import refuse_outside_development


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_refused_outside_development(monkeypatch, environment):
    monkeypatch.setattr(settings, "ENVIRONMENT", environment)
    with pytest.raises(SystemExit) as exc:
        refuse_outside_development()
    assert exc.value.code == 2


@pytest.mark.parametrize("environment", ["development", "test"])
def test_allowed_in_development(monkeypatch, environment):
    monkeypatch.setattr(settings, "ENVIRONMENT", environment)
    refuse_outside_development()
