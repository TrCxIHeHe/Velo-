"""Who may use simulation features (simulated payments, the dock simulator).

* Outside production: any authenticated user.
* In production: only users listed in ``DEMO_USER_ALLOWLIST`` by user UUID or
  E.164 phone number (comma-separated).

Simulated credit is demo money: it can never pay for a real (hardware) ride
and is never counted as revenue.
"""
from __future__ import annotations

from typing import Protocol
from uuid import UUID

from app.config import settings


class _UserLike(Protocol):
    id: UUID
    phone_number: str


def simulation_allowed(user: _UserLike) -> bool:
    if settings.ENVIRONMENT != "production":
        return True
    allowlist = settings.demo_allowlist
    return str(user.id) in allowlist or (bool(user.phone_number) and user.phone_number in allowlist)
