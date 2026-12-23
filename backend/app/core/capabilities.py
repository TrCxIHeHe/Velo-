"""Release capability gates.

A real-world capability (physical dock hardware, real-money settlement) is
enabled only when ALL of the following hold:

1. Every prerequisite for it has actually been implemented and tested. A
   prerequisite name is added to ``IMPLEMENTED_PREREQUISITES`` only by the
   change that implements it, together with its test module
   ``tests/capabilities/test_<name>.py`` (enforced by
   tests/core/test_capabilities.py).
2. ``RELEASE_STAGE`` has reached the capability's stage.
3. A release approval reference is configured.

``RELEASE_STAGE`` or credentials alone never enable anything.

This module must not import ``app.config`` at import time (config imports it).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from app.config import Settings

HARDWARE_PREREQUISITES: frozenset[str] = frozenset(
    {
        "per_dock_auth",
        "credential_provisioning",
        "dock_identity_binding",
        "authenticated_camera_scan",
        "firmware_integration_tests",
    }
)

REAL_PAYMENT_PREREQUISITES: frozenset[str] = frozenset(
    {
        "payment_order_persistence",
        "order_reconciliation",  # order id / user / amount / currency
        "webhook_verification",
        "duplicate_event_handling",
        "real_payment_pg_tests",
    }
)

# Stage 2 (HW-H01..HW-H03) implements device identity and authenticated scans.
# Still missing: firmware_integration_tests (hardware-in-the-loop firmware <->
# backend tests in CI). Until it exists, staging/production refuse
# HARDWARE_ENABLED. Nothing real-payment-related is implemented.
IMPLEMENTED_PREREQUISITES: frozenset[str] = frozenset(
    {
        "per_dock_auth",  # HW-H01: signed, replay-protected device requests
        "credential_provisioning",  # HW-H01: per-device keys, rotation, revocation
        "dock_identity_binding",  # HW-H01/H03: dock resolved from the device registry
        "authenticated_camera_scan",  # HW-H03: authenticated, validated scan endpoint
    }
)

HARDWARE_MIN_STAGE = 2
REAL_PAYMENTS_MIN_STAGE = 3


def missing_hardware_prerequisites() -> frozenset[str]:
    return HARDWARE_PREREQUISITES - IMPLEMENTED_PREREQUISITES


def missing_real_payment_prerequisites() -> frozenset[str]:
    return REAL_PAYMENT_PREREQUISITES - IMPLEMENTED_PREREQUISITES


def hardware_ready(settings: Settings) -> bool:
    return (
        not missing_hardware_prerequisites()
        and settings.RELEASE_STAGE >= HARDWARE_MIN_STAGE
        and bool(settings.HARDWARE_RELEASE_APPROVAL_ID)
    )


def real_payments_ready(settings: Settings) -> bool:
    return (
        not missing_real_payment_prerequisites()
        and settings.RELEASE_STAGE >= REAL_PAYMENTS_MIN_STAGE
        and bool(settings.REAL_PAYMENT_RELEASE_APPROVAL_ID)
    )
