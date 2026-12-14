"""Capability prerequisites (Stage 1 boundary).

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


def test_stage1_implements_nothing():
    assert capabilities.IMPLEMENTED_PREREQUISITES == frozenset()
    assert capabilities.missing_hardware_prerequisites() == capabilities.HARDWARE_PREREQUISITES
    assert capabilities.missing_real_payment_prerequisites() == capabilities.REAL_PAYMENT_PREREQUISITES
