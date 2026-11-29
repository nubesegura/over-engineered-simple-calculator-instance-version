"""The `CalculationPerformed` message schema, checked field by field (Requirement 3.5)."""

import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from calculator_core.application.ports.inbound import RecordCalculationCommand
from calculator_core.domain.errors import InvalidInputError
from calculator_core.domain.events import MAX_CORRELATION_ID_LENGTH, CalculationPerformed
from calculator_core.domain.operand import validate_operand
from calculator_core.domain.operation import Operation

MAX_BODY_CHARS = 16_384
_FIXED_POINT = re.compile(r"-?\d{1,40}(?:\.\d{1,40})?")
_DETAIL_FIELDS = frozenset(
    {
        "schema_version",
        "calculation_id",
        "operation",
        "operand_a",
        "operand_b",
        "result",
        "occurred_at",
        "correlation_id",
    }
)


class InvalidMessageError(Exception):
    """The message does not match the schema. The text is fixed: it never echoes the body."""


def parse_message(body: str) -> RecordCalculationCommand:
    """Convert one message body into the command, or raise `InvalidMessageError`."""
    if len(body) > MAX_BODY_CHARS:
        raise InvalidMessageError("The message is too large.")
    try:
        envelope = json.loads(body)
    except (ValueError, RecursionError) as error:
        raise InvalidMessageError("The message is not valid JSON.") from error
    if not isinstance(envelope, dict):
        raise InvalidMessageError("The message is not an object.")
    if envelope.get("source") != CalculationPerformed.source:
        raise InvalidMessageError("The message source is not accepted.")
    if envelope.get("detail-type") != CalculationPerformed.detail_type:
        raise InvalidMessageError("The message detail type is not accepted.")
    return _command(envelope.get("detail"))


def correlation_id_of(body: str) -> str | None:
    """Best effort, for logs only: the correlation id if the body carries a sane one."""
    try:
        value = json.loads(body)["detail"]["correlation_id"]
    except (ValueError, RecursionError, KeyError, TypeError):
        return None
    if isinstance(value, str) and 0 < len(value) <= MAX_CORRELATION_ID_LENGTH:
        return value
    return None


def _command(detail: Any) -> RecordCalculationCommand:
    if not isinstance(detail, dict) or detail.keys() != _DETAIL_FIELDS:
        raise InvalidMessageError("The message detail does not match the schema.")
    if not all(isinstance(value, str) for value in detail.values()):
        raise InvalidMessageError("Every detail field must be text.")
    if detail["schema_version"] != CalculationPerformed.schema_version:
        raise InvalidMessageError("The schema version is not accepted.")
    correlation_id = detail["correlation_id"]
    if not 0 < len(correlation_id) <= MAX_CORRELATION_ID_LENGTH:
        raise InvalidMessageError("The correlation id is not valid.")
    try:
        return RecordCalculationCommand(
            calculation_id=UUID(detail["calculation_id"]),
            operation=Operation(detail["operation"]),
            operand_a=validate_operand(_number(detail["operand_a"])),
            operand_b=validate_operand(_number(detail["operand_b"])),
            result=_number(detail["result"]),
            occurred_at=_timestamp(detail["occurred_at"]),
            correlation_id=correlation_id,
        )
    except (ValueError, InvalidInputError) as error:
        raise InvalidMessageError("A detail field has an invalid value.") from error


def _number(text: str) -> Decimal:
    if not _FIXED_POINT.fullmatch(text):
        raise ValueError("not a fixed-point number")
    return Decimal(text)


def _timestamp(text: str) -> datetime:
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError("no time zone")
    return parsed
