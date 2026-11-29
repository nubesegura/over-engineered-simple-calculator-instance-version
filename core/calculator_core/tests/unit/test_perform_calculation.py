"""Criteria 1.1, 1.10, 3.1, 3.2 and 9.4 at use case level, with in-memory adapters only.

The use case has no notifier: reporting unexpected errors is the job of the inbound adapter,
which never reports `InvalidInputError` (the 4xx cases below)."""

import logging
from decimal import Decimal

import pytest

from calculator_core.adapters.outbound.in_memory.notifier import LoggingErrorNotifier
from calculator_core.adapters.outbound.in_memory.publisher import InMemoryEventPublisher
from calculator_core.adapters.outbound.in_memory.system import SystemClock, UuidGenerator
from calculator_core.application.ports.inbound import PerformCalculationCommand
from calculator_core.application.use_cases.perform_calculation import PerformCalculation
from calculator_core.domain.errors import (
    DivisionByZeroError,
    InfrastructureError,
    InvalidInputError,
    InvalidOperandError,
)
from calculator_core.domain.events import CalculationPerformed, InternalErrorOccurred
from calculator_core.domain.operation import Operation
from tests.fakes import FIXED_ID, FIXED_NOW, FailingPublisher, FixedClock, FixedIdGenerator


def _command(
    operation: Operation = Operation.ADD, a: str = "10", b: str = "5"
) -> PerformCalculationCommand:
    return PerformCalculationCommand(operation, Decimal(a), Decimal(b), "corr-1")


def test_returns_the_calculation_and_publishes_one_event() -> None:
    publisher = InMemoryEventPublisher()
    use_case = PerformCalculation(publisher, FixedClock(), FixedIdGenerator())

    calculation = use_case.execute(_command())

    assert calculation.id == FIXED_ID
    assert calculation.operation is Operation.ADD
    assert (calculation.operand_a, calculation.operand_b) == (Decimal("10"), Decimal("5"))
    assert calculation.result == Decimal("15")
    assert calculation.occurred_at == FIXED_NOW
    assert calculation.correlation_id == "corr-1"
    assert publisher.events == [
        CalculationPerformed(
            calculation_id=FIXED_ID,
            operation="add",
            operand_a=Decimal("10"),
            operand_b=Decimal("5"),
            result=Decimal("15"),
            occurred_at=FIXED_NOW,
            correlation_id="corr-1",
        )
    ]
    assert publisher.events[0].schema_version == "1.0"


@pytest.mark.parametrize(
    ("operation", "a", "b", "error"),
    [
        (Operation.DIV, "1", "0", DivisionByZeroError),
        (Operation.ADD, "NaN", "1", InvalidOperandError),
        (Operation.ADD, "1e16", "1", InvalidOperandError),
        (Operation.ADD, "1", "1e-16", InvalidOperandError),
    ],
)
def test_invalid_input_raises_before_any_publication(
    operation: Operation, a: str, b: str, error: type[InvalidInputError]
) -> None:
    publisher = InMemoryEventPublisher()
    use_case = PerformCalculation(publisher, FixedClock(), FixedIdGenerator())

    with pytest.raises(error):
        use_case.execute(_command(operation, a, b))

    assert publisher.events == []


def test_publisher_failure_surfaces_as_infrastructure_error() -> None:
    use_case = PerformCalculation(FailingPublisher(), FixedClock(), FixedIdGenerator())

    with pytest.raises(InfrastructureError):
        use_case.execute(_command())


def test_system_adapters_produce_distinct_ids_and_aware_times() -> None:
    assert SystemClock().now().tzinfo is not None
    generator = UuidGenerator()
    assert generator.new_id() != generator.new_id()


def test_logging_notifier_records_and_logs_the_report(caplog: pytest.LogCaptureFixture) -> None:
    notifier = LoggingErrorNotifier()
    report = InternalErrorOccurred.from_exception(
        service="calculator-api", environment="local", error=KeyError("x"), correlation_id="c-1"
    )

    with caplog.at_level(logging.ERROR):
        notifier.notify(report)

    assert notifier.reports == [report]
    assert "KeyError: An internal error occurred." in caplog.text
    assert "c-1" in caplog.text
