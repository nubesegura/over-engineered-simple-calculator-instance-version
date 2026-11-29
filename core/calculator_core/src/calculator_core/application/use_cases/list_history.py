from calculator_core.application.cursor import HistoryCursor, decode_cursor, encode_cursor
from calculator_core.application.errors import InvalidQueryError
from calculator_core.application.ports.inbound import HistoryItem, HistoryResult, ListHistoryQuery
from calculator_core.application.ports.outbound import CalculationRepository
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.operand import format_decimal

MAX_PAGE_SIZE = 100


class ListHistory:
    def __init__(self, repository: CalculationRepository) -> None:
        self._repository = repository

    def execute(self, query: ListHistoryQuery) -> HistoryResult:
        if query.limit < 1:
            raise InvalidQueryError("limit must be greater than 0.")
        after = None if query.cursor is None else decode_cursor(query.cursor)
        page = self._repository.list_recent(min(query.limit, MAX_PAGE_SIZE), after)
        next_cursor = encode_cursor(_position(page.items[-1])) if page.has_more else None
        return HistoryResult(items=[_item(c) for c in page.items], next_cursor=next_cursor)


def _position(calculation: Calculation) -> HistoryCursor:
    return HistoryCursor(occurred_at=calculation.occurred_at, calculation_id=calculation.id)


def _item(calculation: Calculation) -> HistoryItem:
    return HistoryItem(
        calculation_id=str(calculation.id),
        operation=calculation.operation.value,
        a=format_decimal(calculation.operand_a),
        b=format_decimal(calculation.operand_b),
        result=format_decimal(calculation.result),
        occurred_at=calculation.occurred_at.isoformat(),
    )
