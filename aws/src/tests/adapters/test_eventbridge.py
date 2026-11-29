"""EventBridge publisher and error notifier (task 5.3), clients stubbed."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from botocore.exceptions import BotoCoreError, ClientError, ReadTimeoutError

from calculator_aws.adapters.outbound import clients
from calculator_aws.adapters.outbound.eventbridge import (
    EventBridgeErrorNotifier,
    EventBridgePublisher,
)
from calculator_core.domain.errors import InfrastructureError
from calculator_core.domain.events import (
    MAX_ERROR_MESSAGE_LENGTH,
    CalculationPerformed,
    InternalErrorOccurred,
)

BUS = "evb-test"


class StubEvents:
    def __init__(self, response: dict[str, Any] | None = None, error: Exception | None = None):
        self.response = response or {"FailedEntryCount": 0, "Entries": [{"EventId": "e"}]}
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def put_events(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


def performed() -> CalculationPerformed:
    return CalculationPerformed(
        calculation_id=UUID(int=1),
        operation="add",
        operand_a=Decimal("0.1"),
        operand_b=Decimal("0.2"),
        result=Decimal("0.3"),
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        correlation_id="corr-1",
    )


def test_publisher_sends_one_entry_with_the_event_fields() -> None:
    client = StubEvents()

    EventBridgePublisher(client, BUS).publish(performed())

    (call,) = client.calls
    (entry,) = call["Entries"]
    assert entry["EventBusName"] == BUS
    assert entry["Source"] == "calculator.core"
    assert entry["DetailType"] == "CalculationPerformed"
    assert json.loads(entry["Detail"]) == performed().to_detail()
    assert json.loads(entry["Detail"])["schema_version"] == "1.0"


def test_failed_entry_raises() -> None:
    client = StubEvents({"FailedEntryCount": 1, "Entries": [{"ErrorCode": "x"}]})

    with pytest.raises(InfrastructureError):
        EventBridgePublisher(client, BUS).publish(performed())


@pytest.mark.parametrize(
    "error",
    [
        ClientError({"Error": {"Code": "AccessDenied", "Message": "secret"}}, "PutEvents"),
        ReadTimeoutError(endpoint_url="https://events.invalid"),
        BotoCoreError(),
    ],
)
def test_client_errors_raise_without_provider_text(error: Exception) -> None:
    with pytest.raises(InfrastructureError) as raised:
        EventBridgePublisher(StubEvents(error=error), BUS).publish(performed())

    assert raised.value.original_error is error
    assert "secret" not in str(raised.value)


def test_notifier_sends_the_internal_error_event_to_the_same_bus() -> None:
    client = StubEvents()
    event = InternalErrorOccurred.from_exception(
        service="calc-api",
        environment="dev",
        error=ValueError("operand 12345 and token abc"),
        correlation_id="corr-1",
    )

    EventBridgeErrorNotifier(client, BUS).notify(event)

    (entry,) = client.calls[0]["Entries"]
    detail = json.loads(entry["Detail"])
    assert entry["EventBusName"] == BUS
    assert entry["Source"] == "calculator.errors"
    assert entry["DetailType"] == "InternalErrorOccurred"
    assert set(detail) == {
        "service",
        "environment",
        "error_type",
        "error_message",
        "correlation_id",
    }
    assert len(detail["error_message"]) <= MAX_ERROR_MESSAGE_LENGTH
    assert "12345" not in entry["Detail"]
    assert "token" not in entry["Detail"]


def test_notifier_failure_is_raised_to_the_caller() -> None:
    event = InternalErrorOccurred.from_exception(
        service="calc-api", environment="dev", error=ValueError("x"), correlation_id=None
    )

    with pytest.raises(InfrastructureError):
        EventBridgeErrorNotifier(StubEvents({"FailedEntryCount": 1}), BUS).notify(event)
    with pytest.raises(InfrastructureError):
        EventBridgeErrorNotifier(StubEvents(error=BotoCoreError()), BUS).notify(event)


@pytest.mark.parametrize("service", ["events", "dynamodb"])
def test_request_path_clients_have_short_timeouts_and_bounded_retries(service: str) -> None:
    client = clients.build_client(service)
    config = client.meta.config

    assert config.connect_timeout == clients.CONNECT_TIMEOUT_SECONDS <= 3
    assert config.read_timeout == clients.READ_TIMEOUT_SECONDS <= 5
    assert config.retries["total_max_attempts"] == clients.MAX_ATTEMPTS <= 2
    worst = clients.MAX_ATTEMPTS * (config.connect_timeout + config.read_timeout)
    assert worst <= 10
