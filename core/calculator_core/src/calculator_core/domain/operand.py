"""Operands: parsing from request values, business limits and fixed-point formatting."""

from decimal import Decimal, InvalidOperation
from typing import Any

from calculator_core.domain.errors import InvalidOperandError

# Business limits. Bounding both the magnitude and the number of decimal places keeps every
# result small: without the second limit a 12-byte operand such as 1e-5000000 is printed in
# fixed notation as a 5-million-digit string.
MAX_ABS_OPERAND = Decimal("1e15")
MAX_DECIMAL_PLACES = 15


def parse_operand(raw: Any, name: str) -> Decimal:
    """Convert a JSON number or a numeric string (surrounding spaces ignored) to a Decimal.

    Raises `InvalidOperandError` for booleans, null, objects, arrays and non-numeric text.
    The limits are checked later by `validate_operand`.
    """
    # bool is a subclass of int in Python: true and false are not valid operands.
    if isinstance(raw, bool) or not isinstance(raw, int | float | str | Decimal):
        raise InvalidOperandError(f"Field '{name}' must be a number.")
    try:
        return Decimal(str(raw).strip())
    except (InvalidOperation, ValueError) as error:
        # ValueError: str() of an int with more than 4300 digits is refused by Python.
        raise InvalidOperandError(f"Field '{name}' must be a number.") from error


def validate_operand(value: Decimal) -> Decimal:
    """Domain rule: an operand must be finite, within range and not overly precise."""
    if not value.is_finite():
        raise InvalidOperandError("Operands must be finite numbers.")
    # copy_abs() is exact: abs() rounds to the context precision (so 1e15 plus a tiny amount
    # would pass) and overflows on exponents such as 1e99999999.
    if value.copy_abs() > MAX_ABS_OPERAND:
        raise InvalidOperandError(
            f"Operands must be between -{MAX_ABS_OPERAND} and {MAX_ABS_OPERAND}."
        )
    # The raw exponent (not the normalized one) is checked on purpose: "1.000...0" with
    # thousands of zeros is mathematically 1, but it would be echoed back verbatim.
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -MAX_DECIMAL_PLACES:
        raise InvalidOperandError(
            f"Operands must have at most {MAX_DECIMAL_PLACES} decimal places."
        )
    return value


def format_decimal(value: Decimal) -> str:
    """Serialize a Decimal in fixed-point notation, without losing precision.

    `str(Decimal("10") / Decimal("0.5"))` produces "2E+1"; this returns "20".
    """
    return format(value, "f")
