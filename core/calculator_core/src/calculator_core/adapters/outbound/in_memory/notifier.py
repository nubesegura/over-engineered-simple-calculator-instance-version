import logging

from calculator_core.domain.events import InternalErrorOccurred

logger = logging.getLogger(__name__)


class LoggingErrorNotifier:
    """Default for local runs and tests: keeps the report and writes it to the log."""

    def __init__(self) -> None:
        self.reports: list[InternalErrorOccurred] = []

    def notify(self, event: InternalErrorOccurred) -> None:
        self.reports.append(event)
        logger.error(
            "Internal error reported: service=%s environment=%s error=%s correlation_id=%s",
            event.service,
            event.environment,
            event.error_message,
            event.correlation_id,
        )
