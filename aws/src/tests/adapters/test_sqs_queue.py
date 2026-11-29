"""SQS queue adapter against moto."""

from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from moto import mock_aws

from calculator_aws.adapters.outbound.sqs_queue import QueueMessage, SqsQueue


@pytest.fixture
def sqs() -> Iterator[Any]:
    with mock_aws():
        yield boto3.client("sqs", region_name="us-east-2")


def test_receive_returns_bodies_and_delete_removes_them(sqs: Any) -> None:
    url = sqs.create_queue(QueueName="history", Attributes={"VisibilityTimeout": "0"})["QueueUrl"]
    sqs.send_message(QueueUrl=url, MessageBody="one")
    queue = SqsQueue(sqs, url)

    (message,) = queue.receive()
    assert message.body == "one"

    queue.delete(message)
    attributes = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    assert attributes["ApproximateNumberOfMessages"] == "0"


def test_receive_asks_for_the_long_poll_wait() -> None:
    calls: list[dict[str, Any]] = []

    class Client:
        def receive_message(self, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return {}

    assert SqsQueue(Client(), "url").receive() == []
    assert calls[0]["WaitTimeSeconds"] == 20


def test_entries_without_a_receipt_handle_are_skipped() -> None:
    class Client:
        def receive_message(self, **_: Any) -> dict[str, Any]:
            return {"Messages": [{"Body": "x"}, {"ReceiptHandle": "r"}]}

    assert SqsQueue(Client(), "url").receive() == [QueueMessage("r", "")]
