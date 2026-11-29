"""Criteria 3.1 and 9.4: the two events and their wire form."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from calculator_core.domain.events import (
    MAX_CORRELATION_ID_LENGTH,
    MAX_ERROR_MESSAGE_LENGTH,
    CalculationPerformed,
    InternalErrorOccurred,
)

CALCULATION_ID = UUID("12345678-1234-5678-1234-567812345678")
OCCURRED_AT = datetime(2026, 1, 1, 12, 0, 0, 250000, tzinfo=UTC)


def _performed() -> CalculationPerformed:
    return CalculationPerformed(
        calculation_id=CALCULATION_ID,
        operation="div",
        operand_a=Decimal("10"),
        operand_b=Decimal("0.5"),
        result=Decimal("2E+1"),
        occurred_at=OCCURRED_AT,
        correlation_id="req-1",
    )


def test_calculation_performed_identity() -> None:
    event = _performed()

    assert event.source == "calculator.core"
    assert event.detail_type == "CalculationPerformed"
    assert event.schema_version == "1.0"


def test_calculation_performed_detail_has_the_fields_of_criterion_3_1() -> None:
    assert _performed().to_detail() == {
        "schema_version": "1.0",
        "calculation_id": "12345678-1234-5678-1234-567812345678",
        "operation": "div",
        "operand_a": "10",
        "operand_b": "0.5",
        "result": "20",
        "occurred_at": "2026-01-01T12:00:00.250000+00:00",
        "correlation_id": "req-1",
    }


def test_internal_error_identity_and_detail() -> None:
    event = InternalErrorOccurred(
        service="calculator-api",
        environment="dev",
        error_type="KeyError",
        error_message="KeyError: An internal error occurred.",
        correlation_id="req-9",
    )

    assert event.source == "calculator.errors"
    assert event.detail_type == "InternalErrorOccurred"
    assert event.to_detail() == {
        "service": "calculator-api",
        "environment": "dev",
        "error_type": "KeyError",
        "error_message": "KeyError: An internal error occurred.",
        "correlation_id": "req-9",
    }


def test_internal_error_from_exception_carries_only_class_name_and_fixed_text() -> None:
    sensitive_text = "operand 123.456 Bearer eyJhbGciOi header"
    event = InternalErrorOccurred.from_exception(
        service="calculator-api",
        environment="prod",
        error=ValueError(sensitive_text),
        correlation_id="req-2",
    )

    assert event.error_type == "ValueError"
    assert event.error_message == "ValueError: An internal error occurred."
    assert event.correlation_id == "req-2"
    for value in event.to_detail().values():
        assert "123.456" not in str(value)
        assert "Bearer" not in str(value)


def test_internal_error_fields_are_cut_to_a_fixed_length() -> None:
    class VeryLongNamedError(Exception):
        pass

    VeryLongNamedError.__name__ = "E" * 1000
    event = InternalErrorOccurred.from_exception(
        service="calculator-api",
        environment="dev",
        error=VeryLongNamedError(),
        correlation_id="c" * 1000,
    )

    assert len(event.error_message) == MAX_ERROR_MESSAGE_LENGTH
    assert len(event.error_type) <= MAX_ERROR_MESSAGE_LENGTH
    assert event.correlation_id is not None
    assert len(event.correlation_id) == MAX_CORRELATION_ID_LENGTH


def test_internal_error_without_correlation_id() -> None:
    event = InternalErrorOccurred.from_exception(
        service="s", environment="local", error=RuntimeError("x"), correlation_id=None
    )

    assert event.correlation_id is None
    assert event.to_detail()["correlation_id"] is None


@pytest.mark.parametrize("field", ["calculation_id", "operation", "result"])
def test_events_are_immutable(field: str) -> None:
    with pytest.raises(AttributeError):
        setattr(_performed(), field, "x")
