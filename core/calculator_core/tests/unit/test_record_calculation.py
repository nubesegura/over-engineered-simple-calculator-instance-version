"""Criteria 3.3, 3.4 and 5.5: the idempotent write."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from calculator_core.adapters.outbound.in_memory.repository import InMemoryCalculationRepository
from calculator_core.application.ports.inbound import RecordCalculationCommand
from calculator_core.application.ports.outbound import RecordOutcome
from calculator_core.application.use_cases.record_calculation import RecordCalculation
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.errors import InfrastructureError
from calculator_core.domain.operation import Operation
from tests.fakes import FIXED_ID, FIXED_NOW, FailingRepository


def _command(calculation_id: UUID = FIXED_ID) -> RecordCalculationCommand:
    return RecordCalculationCommand(
        calculation_id=calculation_id,
        operation=Operation.MUL,
        operand_a=Decimal("2"),
        operand_b=Decimal("3"),
        result=Decimal("6"),
        occurred_at=datetime(2026, 1, 1, 10, tzinfo=UTC),
        correlation_id="corr-7",
    )


def test_first_delivery_is_stored_with_every_field() -> None:
    repository = InMemoryCalculationRepository()

    outcome = RecordCalculation(repository).execute(_command())

    assert outcome is RecordOutcome.STORED
    assert outcome.value == "stored"
    assert repository.calculations == {
        str(FIXED_ID): Calculation(
            id=FIXED_ID,
            operation=Operation.MUL,
            operand_a=Decimal("2"),
            operand_b=Decimal("3"),
            result=Decimal("6"),
            occurred_at=datetime(2026, 1, 1, 10, tzinfo=UTC),
            correlation_id="corr-7",
        )
    }


def test_second_delivery_of_the_same_event_is_a_duplicate_with_one_record() -> None:
    repository = InMemoryCalculationRepository()
    use_case = RecordCalculation(repository)

    first = use_case.execute(_command())
    second = use_case.execute(_command())

    assert (first, second) == (RecordOutcome.STORED, RecordOutcome.DUPLICATE)
    assert second.value == "duplicate"
    assert len(repository.calculations) == 1


def test_a_duplicate_does_not_overwrite_the_first_record() -> None:
    repository = InMemoryCalculationRepository()
    use_case = RecordCalculation(repository)
    use_case.execute(_command())
    later = RecordCalculationCommand(
        calculation_id=FIXED_ID,
        operation=Operation.ADD,
        operand_a=Decimal("1"),
        operand_b=Decimal("1"),
        result=Decimal("2"),
        occurred_at=FIXED_NOW,
        correlation_id="other",
    )

    use_case.execute(later)

    assert repository.calculations[str(FIXED_ID)].correlation_id == "corr-7"


def test_repository_failure_propagates() -> None:
    with pytest.raises(InfrastructureError):
        RecordCalculation(FailingRepository()).execute(_command())
