"""Criteria 1.3, 1.5 and 1.6: operand parsing, limits and fixed-point formatting."""

from decimal import Decimal
from typing import Any

import pytest

from calculator_core.domain.errors import InvalidOperandError
from calculator_core.domain.operand import format_decimal, parse_operand, validate_operand


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (5, "5"),
        (2.5, "2.5"),
        ("0.1", "0.1"),
        ("  7  ", "7"),
        ("\t-3.50\n", "-3.50"),
        (Decimal("1.25"), "1.25"),
        ("1e3", "1E+3"),
    ],
)
def test_parse_accepts_numbers_and_numeric_strings(raw: Any, expected: str) -> None:
    assert parse_operand(raw, "a") == Decimal(expected)


@pytest.mark.parametrize(
    "raw",
    [True, False, None, {"x": 1}, [1], ["1"], "abc", "", "   ", "1,5", "0x10", "1 2", b"1"],
)
def test_parse_rejects_other_types_and_non_numeric_strings(raw: Any) -> None:
    with pytest.raises(InvalidOperandError) as error:
        parse_operand(raw, "b")

    assert str(error.value) == "Field 'b' must be a number."
    assert error.value.code == "INVALID_OPERAND"


@pytest.mark.parametrize(
    "raw", ["NaN", "sNaN", "Infinity", "-Infinity", float("nan"), float("inf")]
)
def test_non_finite_operands_are_rejected(raw: Any) -> None:
    with pytest.raises(InvalidOperandError, match="finite"):
        validate_operand(parse_operand(raw, "a"))


@pytest.mark.parametrize("raw", ["1e16", "-1e16", "1000000000000000.000000000000001", "1e99999999"])
def test_operands_above_the_magnitude_limit_are_rejected(raw: str) -> None:
    with pytest.raises(InvalidOperandError, match="between"):
        validate_operand(parse_operand(raw, "a"))


def test_integer_with_too_many_digits_is_a_non_number() -> None:
    with pytest.raises(InvalidOperandError, match="must be a number"):
        parse_operand(10**5000, "a")


def test_exponent_beyond_the_decimal_range_is_a_non_number() -> None:
    with pytest.raises(InvalidOperandError, match="must be a number"):
        parse_operand("1e9999999999999999999999", "a")


@pytest.mark.parametrize("raw", ["1e15", "-1e15", "0.000000000000001", "-0", "0.000", "1.5e1"])
def test_operands_at_the_limits_are_accepted(raw: str) -> None:
    value = parse_operand(raw, "a")

    assert validate_operand(value) is value


@pytest.mark.parametrize(
    "raw", ["1e-16", "1.0000000000000000", "0E-30", "1e-5000000", "0." + "0" * 5000]
)
def test_operands_with_more_than_fifteen_decimal_places_are_rejected(raw: str) -> None:
    with pytest.raises(InvalidOperandError, match="15 decimal places"):
        validate_operand(parse_operand(raw, "a"))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2E+1", "20"),
        ("0.3", "0.3"),
        ("1E+15", "1000000000000000"),
        ("1E-15", "0.000000000000001"),
        ("0.000", "0.000"),
        ("-0", "-0"),
        ("1E-30", "0.000000000000000000000000000001"),
    ],
)
def test_format_uses_fixed_point_notation(value: str, expected: str) -> None:
    assert format_decimal(Decimal(value)) == expected
