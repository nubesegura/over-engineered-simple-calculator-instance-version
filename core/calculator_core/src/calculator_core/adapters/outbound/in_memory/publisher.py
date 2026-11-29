from calculator_core.domain.events import CalculationPerformed


class InMemoryEventPublisher:
    """Default for local runs and tests: keeps the events in a list."""

    def __init__(self) -> None:
        self.events: list[CalculationPerformed] = []

    def publish(self, event: CalculationPerformed) -> None:
        self.events.append(event)
