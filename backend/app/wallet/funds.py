"""Wallet fund rules (Stage 1). The ONLY place that decides which fund a
ledger source may move.

Two isolated funds, no fallback and no cross-subsidy:
  REAL       real money; 0 until real payments are enabled (Stage 3).
  SIMULATED  demo credit; never real money.

Source -> fund:
  SIMULATED_TOPUP         SIMULATED (simulated payment orders)
  TOPUP                   REAL      (Razorpay; refused until real_payments_ready())
  RIDE_FARE               decided by the ride's activation_source (ride service)
  ADMIN_ADJUSTMENT        explicit, chosen by the admin
  LEGACY_OPENING_BALANCE  written only by migration 20261212_0002
  LEGACY_TOPUP            pre-Stage-1 top-ups, relabelled by 20261212_0002
                          (SIMULATED; never written by application code)
  REFUND                  refused in Stage 1 (no refund feature; see
                          docs/domain/wallet_funds.md for the future rule)
"""
from __future__ import annotations

from app.models.wallet import FUND_REAL, FUND_SIMULATED, FUND_TYPES

SOURCE_TOPUP = "TOPUP"
SOURCE_SIMULATED_TOPUP = "SIMULATED_TOPUP"
SOURCE_RIDE_FARE = "RIDE_FARE"
SOURCE_ADMIN_ADJUSTMENT = "ADMIN_ADJUSTMENT"
SOURCE_REFUND = "REFUND"
SOURCE_LEGACY_OPENING_BALANCE = "LEGACY_OPENING_BALANCE"
SOURCE_LEGACY_TOPUP = "LEGACY_TOPUP"

# Sources whose fund is fixed. Sources absent from this map take an explicit
# fund from the caller (RIDE_FARE, ADMIN_ADJUSTMENT).
FIXED_FUND_BY_SOURCE: dict[str, str] = {
    SOURCE_SIMULATED_TOPUP: FUND_SIMULATED,
    SOURCE_TOPUP: FUND_REAL,
}
CALLER_CHOSEN_FUND_SOURCES = frozenset({SOURCE_RIDE_FARE, SOURCE_ADMIN_ADJUSTMENT})
# Never written by application code in Stage 1.
FORBIDDEN_SOURCES = frozenset({SOURCE_REFUND, SOURCE_LEGACY_OPENING_BALANCE, SOURCE_LEGACY_TOPUP})

__all__ = [
    "CALLER_CHOSEN_FUND_SOURCES", "FIXED_FUND_BY_SOURCE", "FORBIDDEN_SOURCES", "FUND_REAL",
    "FUND_SIMULATED", "FUND_TYPES", "SOURCE_ADMIN_ADJUSTMENT", "SOURCE_LEGACY_OPENING_BALANCE",
    "SOURCE_LEGACY_TOPUP", "SOURCE_REFUND", "SOURCE_RIDE_FARE", "SOURCE_SIMULATED_TOPUP", "SOURCE_TOPUP",
]
