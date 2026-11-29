"""Queue consumer: the inbound adapter for history messages.

A worker loop (any runtime) passes each message body to `HistoryMessageHandler.handle` and
deletes the message only when it returns True; on False it leaves the message so the queue
redrives it and, after the allowed receives, moves it to the dead-letter queue.
"""

import logging

from calculator_core.adapters.inbound.queue.messages import (
    InvalidMessageError,
    correlation_id_of,
    parse_message,
)
from calculator_core.application.use_cases.record_calculation import RecordCalculation

logger = logging.getLogger(__name__)


class HistoryMessageHandler:
    def __init__(self, record_calculation: RecordCalculation) -> None:
        self._record = record_calculation

    def handle(self, body: str) -> bool:
        """Process one message body. Never raises.

        Returns True when the calculation is in the history (stored now or already there),
        so the caller may delete the message. Returns False for an invalid message or any
        failure, so the caller must not delete it.
        """
        correlation = correlation_id_of(body)
        logger.info("Processing message", extra=_ids(correlation))
        try:
            outcome = self._record.execute(parse_message(body))
        except InvalidMessageError as error:
            return self._failed(correlation, reason=str(error))
        except Exception as error:
            return self._failed(correlation, error_type=type(error).__name__)
        logger.info("Message processed", extra={**_ids(correlation), "outcome": outcome.value})
        return True

    def _failed(
        self, correlation: str | None, *, reason: str | None = None, error_type: str | None = None
    ) -> bool:
        fields = _ids(correlation)
        if reason is not None:
            fields["reason"] = reason
        if error_type is not None:
            fields["error_type"] = error_type
        logger.error("Message processing failed", extra={**fields, "outcome": "failed"})
        return False


def _ids(correlation: str | None) -> dict[str, str]:
    return {} if correlation is None else {"correlation_id": correlation}
