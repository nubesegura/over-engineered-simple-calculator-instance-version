from calculator_core.application.ports.inbound import RecordCalculationCommand
from calculator_core.application.ports.outbound import CalculationRepository, RecordOutcome
from calculator_core.domain.calculation import Calculation


class RecordCalculation:
    def __init__(self, repository: CalculationRepository) -> None:
        self._repository = repository

    def execute(self, command: RecordCalculationCommand) -> RecordOutcome:
        """Store the calculation once; a repeated delivery of the same id is a duplicate."""
        return self._repository.save(
            Calculation(
                id=command.calculation_id,
                operation=command.operation,
                operand_a=command.operand_a,
                operand_b=command.operand_b,
                result=command.result,
                occurred_at=command.occurred_at,
                correlation_id=command.correlation_id,
            )
        )
