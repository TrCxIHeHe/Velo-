"""Money helpers.

* Wallet balances, ledger amounts, ride fares and payment orders are stored as
  integer **paise** (``BIGINT``). Integer arithmetic is exact; there is no
  floating-point money anywhere in the write path.
* The tariff table (``dock_pair_fares.amount``) and ``rides.accepted_fare_amount``
  stay ``NUMERIC(10, 2)`` / ``Decimal`` (exact) and are converted to paise at
  settlement with :func:`to_paise`.
* On the wire, legacy rupee fields are JSON numbers with at most two decimals,
  derived from paise with :func:`paise_to_rupees`, so existing clients keep
  parsing one numeric format while new clients read the ``*_paise`` fields.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated

from pydantic import PlainSerializer

TWO_PLACES = Decimal("0.01")
PAISE_PER_RUPEE = 100


def quantize_money(value: Decimal | float | str) -> Decimal:
    return Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def to_paise(value: Decimal | int | str) -> int:
    """Exact rupees -> paise.

    Accepts ``Decimal``, ``int`` or a decimal string with at most two decimal
    places. Floats are refused (binary floats cannot represent most rupee
    amounts exactly; callers must decide how to round them, see
    :func:`legacy_float_to_paise`). More than two decimal places is refused
    rather than silently rounded.
    """
    if isinstance(value, (bool, float)):
        raise TypeError("money must be Decimal, int or str, never float/bool")
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise ValueError("not a decimal amount") from exc
    if not amount.is_finite():
        raise ValueError("amount must be finite")
    exponent = amount.normalize().as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise ValueError("amount has more than 2 decimal places")
    return int((amount * PAISE_PER_RUPEE).to_integral_value(rounding=ROUND_HALF_UP))


def legacy_float_to_paise(value: float) -> int:
    """Convert a legacy Float rupee value to paise, ROUND_HALF_UP.

    Matches the migration backfill (``ROUND(value::numeric * 100)`` in
    PostgreSQL rounds half away from zero, i.e. half-up for positive values).
    Used only by reconciliation tooling, never by the write path.
    """
    return int((Decimal(repr(float(value))) * PAISE_PER_RUPEE).to_integral_value(rounding=ROUND_HALF_UP))


def paise_to_rupees(paise: int) -> Decimal:
    """Exact paise -> rupees as a two-place ``Decimal``."""
    if isinstance(paise, bool) or not isinstance(paise, int):
        raise TypeError("paise must be an int")
    return (Decimal(paise) / PAISE_PER_RUPEE).quantize(TWO_PLACES)


Money = Annotated[Decimal, PlainSerializer(lambda d: float(d), return_type=float, when_used="json")]
