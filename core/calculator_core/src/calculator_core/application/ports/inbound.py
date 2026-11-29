"""Inbound ports: the typed data each use case is invoked with, and what it returns.

Inbound adapters convert the raw request or message into these objects; use cases never
see JSON.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from calculator_core.application.errors import InvalidQueryError
from calculator_core.domain.operation import Operation

DEFAULT_PAGE_SIZE = 20


@dataclass(frozen=True)
class PerformCalculationCommand:
    operation: Operation
    operand_a: Decimal
    operand_b: Decimal
    correlation_id: str


@dataclass(frozen=True)
class RecordCalculationCommand:
    calculation_id: UUID
    operation: Operation
    operand_a: Decimal
    operand_b: Decimal
    result: Decimal
    occurred_at: datetime
    correlation_id: str


@dataclass(frozen=True)
class ListHistoryQuery:
    limit: int = DEFAULT_PAGE_SIZE
    cursor: str | None = None

    @classmethod
    def from_params(cls, limit: str | None, cursor: str | None) -> "ListHistoryQuery":
        """Build the query from raw query-string values. `limit=None` means the default."""
        if limit is None:
            return cls(cursor=cursor)
        try:
            return cls(limit=int(limit), cursor=cursor)
        except ValueError as error:
            raise InvalidQueryError("limit must be an integer.") from error


@dataclass(frozen=True)
class HistoryItem:
    """One history entry as the API shows it: no backend name, numbers as fixed-point text."""

    calculation_id: str
    operation: str
    a: str
    b: str
    result: str
    occurred_at: str


@dataclass(frozen=True)
class HistoryResult:
    items: list[HistoryItem]
    next_cursor: str | None
