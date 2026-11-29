"""History queue access for the worker loop: long polling receive and delete."""

from dataclasses import dataclass
from typing import Any

LONG_POLL_SECONDS = 20
MAX_BATCH = 10


@dataclass(frozen=True)
class QueueMessage:
    receipt_handle: str
    body: str


class SqsQueue:
    def __init__(self, client: Any, queue_url: str) -> None:
        self._client = client
        self._queue_url = queue_url

    def receive(self) -> list[QueueMessage]:
        """Wait up to 20 s for messages. Client errors are raised to the caller."""
        response = self._client.receive_message(
            QueueUrl=self._queue_url,
            MaxNumberOfMessages=MAX_BATCH,
            WaitTimeSeconds=LONG_POLL_SECONDS,
        )
        return [
            QueueMessage(receipt_handle=item["ReceiptHandle"], body=item.get("Body", ""))
            for item in response.get("Messages", [])
            if item.get("ReceiptHandle")
        ]

    def delete(self, message: QueueMessage) -> None:
        self._client.delete_message(QueueUrl=self._queue_url, ReceiptHandle=message.receipt_handle)
