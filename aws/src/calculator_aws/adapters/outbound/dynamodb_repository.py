"""`CalculationRepository` backed by the DynamoDB history table.

Item layout (low-level client, every attribute typed explicitly), the same as the `sls`
reference backend:

- `id` (S): table hash key. `save` is a conditional put on it, so it is idempotent (the queue
  delivers at least once).
- `record_type` (S, always "calculation") and `occurred_at_id` (S, "<UTC timestamp>#<id>"):
  hash and range key of the `by-occurred-at` index that serves the newest-first history. The
  fixed-width UTC timestamp makes the text order chronological and the id suffix breaks ties.
- `operation`, `operand_a`, `operand_b`, `result` (S) and `occurred_at` (S, ISO 8601), plus
  `correlation_id` (S). Numbers are stored as text: DynamoDB numbers hold at most 38 digits.

Only `PutItem` and `Query` are used (instance role scope).
"""

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError

from calculator_core.application.cursor import HistoryCursor
from calculator_core.application.ports.outbound import HistoryPage, RecordOutcome
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.errors import InfrastructureError
from calculator_core.domain.operand import format_decimal
from calculator_core.domain.operation import Operation

RECORD_TYPE = "calculation"
_CONDITION_FAILED = "ConditionalCheckFailedException"


class DynamoDbCalculationRepository:
    def __init__(self, client: Any, table_name: str, index_name: str) -> None:
        self._client = client
        self._table_name = table_name
        self._index_name = index_name

    def save(self, calculation: Calculation) -> RecordOutcome:
        try:
            self._client.put_item(
                TableName=self._table_name,
                Item=_to_item(calculation),
                ConditionExpression="attribute_not_exists(id)",
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == _CONDITION_FAILED:
                return RecordOutcome.DUPLICATE
            raise InfrastructureError("Error saving the calculation.", error) from error
        except BotoCoreError as error:
            raise InfrastructureError("Error saving the calculation.", error) from error
        return RecordOutcome.STORED

    def list_recent(self, limit: int, after: HistoryCursor | None) -> HistoryPage:
        request: dict[str, Any] = {
            "TableName": self._table_name,
            "IndexName": self._index_name,
            "KeyConditionExpression": "record_type = :record_type",
            "ExpressionAttributeValues": {":record_type": {"S": RECORD_TYPE}},
            "ScanIndexForward": False,
            # One extra item tells whether an older one exists.
            "Limit": limit + 1,
        }
        if after is not None:
            request["ExclusiveStartKey"] = _key(after.occurred_at, after.calculation_id)
        try:
            rows: list[dict[str, Any]] = self._client.query(**request)["Items"]
        except (BotoCoreError, ClientError, KeyError) as error:
            raise InfrastructureError("Error listing the calculations.", error) from error
        try:
            items = [_to_calculation(row) for row in rows[:limit]]
        except (KeyError, ValueError, TypeError, InvalidOperation) as error:
            raise InfrastructureError("A stored calculation is malformed.", error) from error
        return HistoryPage(items=items, has_more=len(rows) > limit)


def _sort_key(occurred_at: datetime, calculation_id: UUID) -> str:
    timestamp = occurred_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return f"{timestamp}#{calculation_id}"


def _key(occurred_at: datetime, calculation_id: UUID) -> dict[str, dict[str, str]]:
    """Full key of an index entry (table key and index key), as `ExclusiveStartKey` needs."""
    return {
        "id": {"S": str(calculation_id)},
        "record_type": {"S": RECORD_TYPE},
        "occurred_at_id": {"S": _sort_key(occurred_at, calculation_id)},
    }


def _to_item(calculation: Calculation) -> dict[str, dict[str, str]]:
    return {
        **_key(calculation.occurred_at, calculation.id),
        "operation": {"S": calculation.operation.value},
        "operand_a": {"S": format_decimal(calculation.operand_a)},
        "operand_b": {"S": format_decimal(calculation.operand_b)},
        "result": {"S": format_decimal(calculation.result)},
        "occurred_at": {"S": calculation.occurred_at.isoformat()},
        "correlation_id": {"S": calculation.correlation_id},
    }


def _to_calculation(item: dict[str, Any]) -> Calculation:
    return Calculation(
        id=UUID(item["id"]["S"]),
        operation=Operation(item["operation"]["S"]),
        operand_a=Decimal(item["operand_a"]["S"]),
        operand_b=Decimal(item["operand_b"]["S"]),
        result=Decimal(item["result"]["S"]),
        occurred_at=datetime.fromisoformat(item["occurred_at"]["S"]),
        correlation_id=item["correlation_id"]["S"],
    )
