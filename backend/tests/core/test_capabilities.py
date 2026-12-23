"""Capability prerequisites (Stage 2 boundary).

A prerequisite may be listed in ``IMPLEMENTED_PREREQUISITES`` only by the
change that implements it, together with ``tests/capabilities/test_<name>.py``.
"""
from pathlib import Path

from app.core import capabilities

CAPABILITY_TESTS = Path(__file__).resolve().parents[1] / "capabilities"


def test_every_implemented_prerequisite_has_a_test_module():
    for name in capabilities.IMPLEMENTED_PREREQUISITES:
        assert (CAPABILITY_TESTS / f"test_{name}.py").is_file(), (
            f"missing tests/capabilities/test_{name}.py"
        )


def test_implemented_prerequisites_are_known_names():
    known = capabilities.HARDWARE_PREREQUISITES | capabilities.REAL_PAYMENT_PREREQUISITES
    assert capabilities.IMPLEMENTED_PREREQUISITES <= known


def test_prerequisite_names_are_valid_module_names():
    for name in capabilities.HARDWARE_PREREQUISITES | capabilities.REAL_PAYMENT_PREREQUISITES:
        assert name.isidentifier() and name == name.lower()


def test_stage2_boundary():
    """HW-H01..HW-H03 are implemented; firmware integration tests and every
    real-payment prerequisite are not, so neither capability can be enabled."""
    assert capabilities.IMPLEMENTED_PREREQUISITES == frozenset(
        {"per_dock_auth", "credential_provisioning", "dock_identity_binding",
         "authenticated_camera_scan"}
    )
    assert capabilities.missing_hardware_prerequisites() == {"firmware_integration_tests"}
    assert capabilities.missing_real_payment_prerequisites() == capabilities.REAL_PAYMENT_PREREQUISITES
