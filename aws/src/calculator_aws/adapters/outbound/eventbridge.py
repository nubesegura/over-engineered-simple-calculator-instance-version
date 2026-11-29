"""EventBridge adapters: the calculation event publisher and the error notifier.

Both send one event to the project bus with `PutEvents`; nothing else is called. Failures are
raised as `InfrastructureError` with a fixed text: the provider message is kept only in
`original_error`, and event details are never written to a log here.
"""

import json
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from calculator_core.domain.errors import InfrastructureError
from calculator_core.domain.events import CalculationPerformed, InternalErrorOccurred


def _put_event(
    client: Any, bus_name: str, source: str, detail_type: str, detail: dict[str, Any]
) -> None:
    entry = {
        "EventBusName": bus_name,
        "Source": source,
        "DetailType": detail_type,
        "Detail": json.dumps(detail),
    }
    try:
        response = client.put_events(Entries=[entry])
    except (BotoCoreError, ClientError) as error:
        raise InfrastructureError(f"Error publishing {detail_type}.", error) from error
    if response.get("FailedEntryCount", 0) > 0:
        raise InfrastructureError(f"The bus rejected {detail_type}.")


class EventBridgePublisher:
    """`EventPublisher` that puts `CalculationPerformed` on the bus."""

    def __init__(self, client: Any, bus_name: str) -> None:
        self._client = client
        self._bus_name = bus_name

    def publish(self, event: CalculationPerformed) -> None:
        _put_event(self._client, self._bus_name, event.source, event.detail_type, event.to_detail())


class EventBridgeErrorNotifier:
    """`ErrorNotifier` that puts `InternalErrorOccurred` on the same bus.

    The payload is built by the core from the exception class and a fixed text, capped in
    length (S-04); this adapter adds nothing to it. Its failure is raised to the caller.
    """

    def __init__(self, client: Any, bus_name: str) -> None:
        self._client = client
        self._bus_name = bus_name

    def notify(self, event: InternalErrorOccurred) -> None:
        _put_event(self._client, self._bus_name, event.source, event.detail_type, event.to_detail())
