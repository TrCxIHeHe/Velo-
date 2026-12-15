"""S-H06: exact rupee <-> paise conversion."""
from decimal import Decimal

import pytest

from app.core.money import legacy_float_to_paise, paise_to_rupees, to_paise


@pytest.mark.parametrize(
    "value, paise",
    [
        (Decimal(0), 0), (Decimal("0.01"), 1), (Decimal(1), 100), (Decimal("12.5"), 1250),
        (Decimal("150.10"), 15010), ("99.99", 9999), (" 20 ", 2000), (7, 700), (Decimal("1E+2"), 10000),
        (Decimal("2.500"), 250),  # trailing zeros are not extra precision
    ],
)
def test_to_paise_is_exact(value, paise):
    assert to_paise(value) == paise


@pytest.mark.parametrize("value", [Decimal("0.001"), "1.005", "12.345"])
def test_to_paise_rejects_sub_paise_input(value):
    with pytest.raises(ValueError, match="2 decimal places"):
        to_paise(value)


@pytest.mark.parametrize("value", [0.1, 1.0, True])
def test_to_paise_rejects_float_and_bool(value):
    with pytest.raises(TypeError):
        to_paise(value)


@pytest.mark.parametrize("value", ["abc", "NaN", "Infinity", ""])
def test_to_paise_rejects_non_numbers(value):
    with pytest.raises(ValueError):
        to_paise(value)


@pytest.mark.parametrize(
    "value, paise",
    [(0.1 + 0.2, 30), (150.1, 15010), (0.005, 1), (0.004, 0), (2.675, 268), (19.999, 2000)],
)
def test_legacy_float_to_paise_rounds_half_up(value, paise):
    assert legacy_float_to_paise(value) == paise


def test_paise_to_rupees_round_trip():
    for paise in (0, 1, 99, 100, 15010, 123456789):
        rupees = paise_to_rupees(paise)
        assert rupees.as_tuple().exponent == -2
        assert to_paise(rupees) == paise


def test_paise_to_rupees_rejects_non_int():
    with pytest.raises(TypeError):
        paise_to_rupees(1.5)
