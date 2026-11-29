"""Domain events. They know nothing about the bus that carries them.

`to_detail()` is the wire form (JSON-safe values) shared by every publisher and consumer.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import ClassVar
from uuid import UUID

from calculator_core.domain.operand import format_decimal

# Fixed caps (S-04): the notification never carries more than this, whatever the error holds.
MAX_ERROR_MESSAGE_LENGTH = 200
MAX_CORRELATION_ID_LENGTH = 128
INTERNAL_ERROR_TEXT = "An internal error occurred."


@dataclass(frozen=True, kw_only=True)
class CalculationPerformed:
    source: ClassVar[str] = "calculator.core"
    detail_type: ClassVar[str] = "CalculationPerformed"
    schema_version: ClassVar[str] = "1.0"

    calculation_id: UUID
    operation: str
    operand_a: Decimal
    operand_b: Decimal
    result: Decimal
    occurred_at: datetime
    correlation_id: str

    def to_detail(self) -> dict[str, str]:
        return {
            "schema_version": self.schema_version,
            "calculation_id": str(self.calculation_id),
            "operation": self.operation,
            "operand_a": format_decimal(self.operand_a),
            "operand_b": format_decimal(self.operand_b),
            "result": format_decimal(self.result),
            "occurred_at": self.occurred_at.isoformat(),
            "correlation_id": self.correlation_id,
        }


@dataclass(frozen=True, kw_only=True)
class InternalErrorOccurred:
    source: ClassVar[str] = "calculator.errors"
    detail_type: ClassVar[str] = "InternalErrorOccurred"

    service: str
    environment: str
    error_type: str
    error_message: str
    correlation_id: str | None

    @classmethod
    def from_exception(
        cls, *, service: str, environment: str, error: Exception, correlation_id: str | None
    ) -> "InternalErrorOccurred":
        """Build the notification from the exception class only.

        The exception text, which may echo operands, headers or tokens, is never copied.
        """
        error_type = type(error).__name__[:MAX_ERROR_MESSAGE_LENGTH]
        return cls(
            service=service,
            environment=environment,
            error_type=error_type,
            error_message=f"{error_type}: {INTERNAL_ERROR_TEXT}"[:MAX_ERROR_MESSAGE_LENGTH],
            correlation_id=None
            if correlation_id is None
            else correlation_id[:MAX_CORRELATION_ID_LENGTH],
        )

    def to_detail(self) -> dict[str, str | None]:
        return {
            "service": self.service,
            "environment": self.environment,
            "error_type": self.error_type,
            "error_message": self.error_message,
            "correlation_id": self.correlation_id,
        }
