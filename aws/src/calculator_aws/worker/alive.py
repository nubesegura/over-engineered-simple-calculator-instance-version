"""The `alive` log line (every 60 s) that the worker-heartbeat alarm counts."""

import logging
import threading
import time
from collections.abc import Callable

ALIVE_INTERVAL_SECONDS = 60.0

logger = logging.getLogger(__name__)


class AliveReporter:
    def __init__(
        self,
        interval: float = ALIVE_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._interval = interval
        self._clock = clock
        self._last: float | None = None

    def report_if_due(self) -> None:
        now = self._clock()
        if self._last is None or now - self._last >= self._interval:
            self._last = now
            logger.info("alive")

    def run_until(self, stop: threading.Event) -> None:
        """Log `alive` now and then every interval until `stop` is set (for a thread)."""
        logger.info("alive")
        while not stop.wait(self._interval):
            logger.info("alive")
