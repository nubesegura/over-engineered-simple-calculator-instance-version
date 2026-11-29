"""Criteria 1.3 to 1.8: exact arithmetic and the domain error taxonomy."""

from decimal import Decimal, localcontext

import pytest

from calculator_core.domain.errors import (
    CalculatorError,
    DivisionByZeroError,
    InfrastructureError,
    InvalidInputError,
    InvalidOperandError,
    ResultOutOfRangeError,
)
from calculator_core.domain.operand import format_decimal
from calculator_core.domain.operation import Operation


def _run(operation: Operation, a: str, b: str) -> str:
    return format_decimal(operation.calculate(Decimal(a), Decimal(b)))


@pytest.mark.parametrize(
    ("operation", "expected"),
    [(Operation.ADD, "7"), (Operation.SUB, "3"), (Operation.MUL, "10"), (Operation.DIV, "2.5")],
)
def test_five_and_two_table(operation: Operation, expected: str) -> None:
    assert _run(operation, "5", "2") == expected


def test_decimal_arithmetic_is_exact() -> None:
    assert _run(Operation.ADD, "0.1", "0.2") == "0.3"


def test_division_result_is_never_scientific() -> None:
    assert _run(Operation.DIV, "10", "0.5") == "20"


def test_operations_are_named_as_in_the_api() -> None:
    assert [operation.value for operation in Operation] == ["add", "sub", "mul", "div"]
    assert Operation("div") is Operation.DIV


@pytest.mark.parametrize("zero", ["0", "-0", "0.000"])
def test_division_by_zero_in_any_form(zero: str) -> None:
    with pytest.raises(DivisionByZeroError) as error:
        Operation.DIV.calculate(Decimal("5"), Decimal(zero))

    assert error.value.code == "DIVISION_BY_ZERO"
    assert str(error.value) == "Division by zero is not allowed."


def test_zero_dividend_is_allowed() -> None:
    assert _run(Operation.DIV, "0", "5") == "0"


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "1e16", "1e-16", "0E-30", "1.0000000000000000"])
@pytest.mark.parametrize("position", [0, 1])
def test_invalid_operands_are_rejected_before_computing(bad: str, position: int) -> None:
    operands = ["1", "1"]
    operands[position] = bad

    with pytest.raises(InvalidOperandError):
        Operation.ADD.calculate(Decimal(operands[0]), Decimal(operands[1]))


def test_limits_keep_results_small() -> None:
    assert _run(Operation.DIV, "1e15", "0.000000000000001") == "1000000000000000000000000000000"
    assert _run(Operation.DIV, "0.000000000000001", "1e15") == "0." + "0" * 29 + "1"


def test_overflow_of_the_decimal_range_is_a_domain_error() -> None:
    with localcontext(Emax=10), pytest.raises(ResultOutOfRangeError) as error:
        Operation.MUL.calculate(Decimal("1e6"), Decimal("1e6"))

    assert error.value.code == "RESULT_OUT_OF_RANGE"
    assert str(error.value) == "The result is out of the supported range."


def test_error_taxonomy() -> None:
    for domain_error in (InvalidOperandError, DivisionByZeroError, ResultOutOfRangeError):
        assert issubclass(domain_error, InvalidInputError)
    assert issubclass(InvalidInputError, CalculatorError)
    assert issubclass(InfrastructureError, CalculatorError)
    assert not issubclass(InfrastructureError, InvalidInputError)
    assert InfrastructureError("down").code == "INTERNAL_ERROR"


def test_infrastructure_error_keeps_the_original_error() -> None:
    cause = TimeoutError("slow")

    assert InfrastructureError("bus failed", cause).original_error is cause
