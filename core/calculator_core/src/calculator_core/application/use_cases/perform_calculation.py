from calculator_core.application.ports.inbound import PerformCalculationCommand
from calculator_core.application.ports.outbound import Clock, EventPublisher, IdGenerator
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.events import CalculationPerformed


class PerformCalculation:
    def __init__(self, publisher: EventPublisher, clock: Clock, id_generator: IdGenerator) -> None:
        self._publisher = publisher
        self._clock = clock
        self._id_generator = id_generator

    def execute(self, command: PerformCalculationCommand) -> Calculation:
        result = command.operation.calculate(command.operand_a, command.operand_b)
        calculation = Calculation(
            id=self._id_generator.new_id(),
            operation=command.operation,
            operand_a=command.operand_a,
            operand_b=command.operand_b,
            result=result,
            occurred_at=self._clock.now(),
            correlation_id=command.correlation_id,
        )
        # If publishing fails, the adapter raises InfrastructureError and the calculation is
        # not reported as done: a 500 the client can retry is preferred over a 200 whose
        # calculation never reaches the history.
        self._publisher.publish(
            CalculationPerformed(
                calculation_id=calculation.id,
                operation=calculation.operation.value,
                operand_a=calculation.operand_a,
                operand_b=calculation.operand_b,
                result=calculation.result,
                occurred_at=calculation.occurred_at,
                correlation_id=calculation.correlation_id,
            )
        )
        return calculation
