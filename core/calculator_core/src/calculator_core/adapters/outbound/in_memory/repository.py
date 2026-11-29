from datetime import UTC, datetime

from calculator_core.application.cursor import HistoryCursor
from calculator_core.application.ports.outbound import HistoryPage, RecordOutcome
from calculator_core.domain.calculation import Calculation

_SortKey = tuple[datetime, str]


class InMemoryCalculationRepository:
    """Default for local runs and tests: a dict keyed by calculation id."""

    def __init__(self) -> None:
        self.calculations: dict[str, Calculation] = {}

    def save(self, calculation: Calculation) -> RecordOutcome:
        key = str(calculation.id)
        if key in self.calculations:
            return RecordOutcome.DUPLICATE
        self.calculations[key] = calculation
        return RecordOutcome.STORED

    def list_recent(self, limit: int, after: HistoryCursor | None) -> HistoryPage:
        ordered = sorted(self.calculations.values(), key=_sort_key, reverse=True)
        if after is not None:
            boundary = (after.occurred_at.astimezone(UTC), str(after.calculation_id))
            ordered = [c for c in ordered if _sort_key(c) < boundary]
        return HistoryPage(items=ordered[:limit], has_more=len(ordered) > limit)


def _sort_key(calculation: Calculation) -> _SortKey:
    return (calculation.occurred_at.astimezone(UTC), str(calculation.id))
