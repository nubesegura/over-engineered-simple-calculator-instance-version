"""EventBridge adapters against moto: events reach a rule target with the expected envelope."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import boto3
import pytest
from moto import mock_aws

from calculator_aws.adapters.outbound.eventbridge import (
    EventBridgeErrorNotifier,
    EventBridgePublisher,
)
from calculator_core.domain.errors import InfrastructureError
from calculator_core.domain.events import CalculationPerformed, InternalErrorOccurred

BUS = "evb-moto"
REGION = "us-east-2"


class Aws:
    def __init__(self) -> None:
        self.events = boto3.client("events", region_name=REGION)
        self.sqs = boto3.client("sqs", region_name=REGION)
        self.events.create_event_bus(Name=BUS)
        self.queue_url = self.sqs.create_queue(QueueName="target")["QueueUrl"]
        arn = self.sqs.get_queue_attributes(QueueUrl=self.queue_url, AttributeNames=["QueueArn"])[
            "Attributes"
        ]["QueueArn"]
        self.events.put_rule(
            Name="all",
            EventBusName=BUS,
            EventPattern=json.dumps({"source": ["calculator.core", "calculator.errors"]}),
        )
        self.events.put_targets(Rule="all", EventBusName=BUS, Targets=[{"Id": "q", "Arn": arn}])

    def delivered(self) -> list[dict[str, Any]]:
        received = self.sqs.receive_message(QueueUrl=self.queue_url, MaxNumberOfMessages=10)
        return [json.loads(m["Body"]) for m in received.get("Messages", [])]


@pytest.fixture
def aws() -> Iterator[Aws]:
    with mock_aws():
        yield Aws()


def test_publisher_delivers_the_calculation_event_to_the_rule_target(aws: Aws) -> None:
    event = CalculationPerformed(
        calculation_id=UUID(int=7),
        operation="add",
        operand_a=Decimal("0.1"),
        operand_b=Decimal("0.2"),
        result=Decimal("0.3"),
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        correlation_id="corr-7",
    )

    EventBridgePublisher(aws.events, BUS).publish(event)

    (body,) = aws.delivered()
    assert body["source"] == "calculator.core"
    assert body["detail-type"] == "CalculationPerformed"
    assert body["detail"] == event.to_detail()


def test_notifier_delivers_the_error_event_with_the_fixed_payload(aws: Aws) -> None:
    event = InternalErrorOccurred.from_exception(
        service="calc",
        environment="dev",
        error=ValueError("secret-operand-marker"),
        correlation_id="req-1",
    )

    EventBridgeErrorNotifier(aws.events, BUS).notify(event)

    (body,) = aws.delivered()
    assert body["source"] == "calculator.errors"
    assert body["detail-type"] == "InternalErrorOccurred"
    assert body["detail"]["error_type"] == "ValueError"
    assert body["detail"]["correlation_id"] == "req-1"
    assert "secret-operand-marker" not in json.dumps(body)


def test_publishing_to_a_missing_bus_raises_an_infrastructure_error(aws: Aws) -> None:
    event = InternalErrorOccurred.from_exception(
        service="calc", environment="dev", error=ValueError("x"), correlation_id=None
    )

    with pytest.raises(InfrastructureError):
        EventBridgeErrorNotifier(aws.events, "absent-bus").notify(event)
