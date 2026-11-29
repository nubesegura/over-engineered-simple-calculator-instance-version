"""DynamoDB history repository against moto (task 5.2)."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

import boto3
import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError
from moto import mock_aws

from calculator_aws.adapters.outbound.dynamodb_repository import DynamoDbCalculationRepository
from calculator_core.application.cursor import HistoryCursor
from calculator_core.application.ports.outbound import RecordOutcome
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.errors import InfrastructureError
from calculator_core.domain.operation import Operation

TABLE = "history-test"
INDEX = "by-occurred-at"
BASE_TIME = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=UTC)


def calculation(n: int, occurred_at: datetime | None = None) -> Calculation:
    return Calculation(
        id=UUID(int=n),
        operation=Operation.DIV,
        operand_a=Decimal("10"),
        operand_b=Decimal("0.5"),
        result=Decimal("2E+1"),
        occurred_at=occurred_at or BASE_TIME + timedelta(seconds=n),
        correlation_id=f"corr-{n}",
    )


@pytest.fixture
def dynamodb() -> Iterator[Any]:
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-2")
        client.create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "record_type", "AttributeType": "S"},
                {"AttributeName": "occurred_at_id", "AttributeType": "S"},
            ],
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": INDEX,
                    "KeySchema": [
                        {"AttributeName": "record_type", "KeyType": "HASH"},
                        {"AttributeName": "occurred_at_id", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )
        yield client


@pytest.fixture
def repository(dynamodb: Any) -> DynamoDbCalculationRepository:
    return DynamoDbCalculationRepository(dynamodb, TABLE, INDEX)


def test_stored_item_has_exactly_the_reference_attributes(
    repository: DynamoDbCalculationRepository, dynamodb: Any
) -> None:
    assert repository.save(calculation(1)) is RecordOutcome.STORED

    item = dynamodb.get_item(TableName=TABLE, Key={"id": {"S": str(UUID(int=1))}})["Item"]
    assert item == {
        "id": {"S": str(UUID(int=1))},
        "record_type": {"S": "calculation"},
        "occurred_at_id": {"S": f"2026-01-01T12:00:01.123456Z#{UUID(int=1)}"},
        "operation": {"S": "div"},
        "operand_a": {"S": "10"},
        "operand_b": {"S": "0.5"},
        "result": {"S": "20"},
        "occurred_at": {"S": "2026-01-01T12:00:01.123456+00:00"},
        "correlation_id": {"S": "corr-1"},
    }


def test_duplicate_put_keeps_the_first_item(
    repository: DynamoDbCalculationRepository, dynamodb: Any
) -> None:
    repository.save(calculation(1))
    changed = Calculation(**{**calculation(1).__dict__, "result": Decimal("99")})

    assert repository.save(changed) is RecordOutcome.DUPLICATE

    items = dynamodb.scan(TableName=TABLE)["Items"]
    assert len(items) == 1
    assert items[0]["result"] == {"S": "20"}


def test_history_is_paged_newest_first_over_three_pages(
    repository: DynamoDbCalculationRepository,
) -> None:
    for n in range(1, 6):
        repository.save(calculation(n))

    first = repository.list_recent(2, None)
    assert [c.id.int for c in first.items] == [5, 4]
    assert first.has_more

    cursor = HistoryCursor(first.items[-1].occurred_at, first.items[-1].id)
    second = repository.list_recent(2, cursor)
    assert [c.id.int for c in second.items] == [3, 2]
    assert second.has_more

    cursor = HistoryCursor(second.items[-1].occurred_at, second.items[-1].id)
    third = repository.list_recent(2, cursor)
    assert [c.id.int for c in third.items] == [1]
    assert not third.has_more


def test_exact_page_has_no_more(repository: DynamoDbCalculationRepository) -> None:
    repository.save(calculation(1))
    repository.save(calculation(2))

    page = repository.list_recent(2, None)

    assert len(page.items) == 2
    assert not page.has_more


def test_empty_table_gives_an_empty_page(repository: DynamoDbCalculationRepository) -> None:
    page = repository.list_recent(5, None)

    assert page.items == []
    assert not page.has_more


def test_ties_on_time_are_ordered_by_id_descending(
    repository: DynamoDbCalculationRepository,
) -> None:
    for n in (1, 2, 3):
        repository.save(calculation(n, occurred_at=BASE_TIME))

    first = repository.list_recent(2, None)
    assert [c.id.int for c in first.items] == [3, 2]
    cursor = HistoryCursor(first.items[-1].occurred_at, first.items[-1].id)
    assert [c.id.int for c in repository.list_recent(2, cursor).items] == [1]


def test_cursor_with_another_offset_points_to_the_same_position(
    repository: DynamoDbCalculationRepository,
) -> None:
    for n in (1, 2, 3):
        repository.save(calculation(n))
    local = calculation(2).occurred_at.astimezone(timezone(timedelta(hours=-5)))

    page = repository.list_recent(5, HistoryCursor(local, UUID(int=2)))

    assert [c.id.int for c in page.items] == [1]


def test_an_item_written_by_hand_with_the_reference_layout_reads_identically(
    repository: DynamoDbCalculationRepository, dynamodb: Any
) -> None:
    identifier = UUID(int=7)
    dynamodb.put_item(
        TableName=TABLE,
        Item={
            "id": {"S": str(identifier)},
            "record_type": {"S": "calculation"},
            "occurred_at_id": {"S": f"2026-01-01T12:00:07.000000Z#{identifier}"},
            "operation": {"S": "mul"},
            "operand_a": {"S": "1.5"},
            "operand_b": {"S": "-2"},
            "result": {"S": "-3.0"},
            "occurred_at": {"S": "2026-01-01T12:00:07+00:00"},
            "correlation_id": {"S": "abc"},
        },
    )

    (item,) = repository.list_recent(10, None).items

    assert item == Calculation(
        id=identifier,
        operation=Operation.MUL,
        operand_a=Decimal("1.5"),
        operand_b=Decimal("-2"),
        result=Decimal("-3.0"),
        occurred_at=datetime(2026, 1, 1, 12, 0, 7, tzinfo=UTC),
        correlation_id="abc",
    )


def test_malformed_stored_item_becomes_an_infrastructure_error(
    repository: DynamoDbCalculationRepository, dynamodb: Any
) -> None:
    dynamodb.put_item(
        TableName=TABLE,
        Item={
            "id": {"S": str(UUID(int=1))},
            "record_type": {"S": "calculation"},
            "occurred_at_id": {"S": "x"},
            "operation": {"S": "pow"},
        },
    )

    with pytest.raises(InfrastructureError):
        repository.list_recent(10, None)


class BrokenClient:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def put_item(self, **_: Any) -> Any:
        raise self._error

    def query(self, **_: Any) -> Any:
        raise self._error


@pytest.mark.parametrize(
    "error",
    [
        ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "secret"}},
            "PutItem",
        ),
        ClientError({"Error": {"Code": "AccessDeniedException", "Message": "secret"}}, "Query"),
        ConnectTimeoutError(endpoint_url="https://dynamodb.invalid"),
    ],
)
def test_client_errors_become_infrastructure_errors_without_provider_text(
    error: Exception,
) -> None:
    repository = DynamoDbCalculationRepository(BrokenClient(error), TABLE, INDEX)

    with pytest.raises(InfrastructureError) as saved:
        repository.save(calculation(1))
    with pytest.raises(InfrastructureError) as listed:
        repository.list_recent(5, None)

    assert saved.value.original_error is error
    assert listed.value.original_error is error
    assert "secret" not in str(saved.value) + str(listed.value)


def test_a_response_without_items_is_an_infrastructure_error() -> None:
    class NoItems:
        def query(self, **_: Any) -> dict[str, Any]:
            return {}

    with pytest.raises(InfrastructureError):
        DynamoDbCalculationRepository(NoItems(), TABLE, INDEX).list_recent(5, None)
