"""Termination signals: SIGTERM and SIGINT ask the worker loop to drain."""

import signal
import threading
from types import FrameType


def install_signal_handlers(stop: threading.Event) -> None:
    """Make SIGTERM and SIGINT set `stop`. Call from the main thread only."""

    def request_stop(signum: int, frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
