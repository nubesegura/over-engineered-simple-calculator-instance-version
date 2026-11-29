"""Alive reporter thread loop and signal handlers."""

import logging
import signal
import threading

import pytest

from calculator_aws.worker.alive import AliveReporter
from calculator_aws.worker.drain import install_signal_handlers


def test_run_until_logs_immediately_and_stops_when_asked(caplog: pytest.LogCaptureFixture) -> None:
    stop = threading.Event()
    with caplog.at_level(logging.INFO, logger="calculator_aws.worker.alive"):
        thread = threading.Thread(target=AliveReporter(interval=0.01).run_until, args=(stop,))
        thread.start()
        for _ in range(500):
            if len(caplog.records) >= 2:
                break
            stop.wait(0.01)
        stop.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert len(caplog.records) >= 2
    assert {r.getMessage() for r in caplog.records} == {"alive"}


def test_sigterm_sets_the_stop_event() -> None:
    stop = threading.Event()
    previous = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
    try:
        install_signal_handlers(stop)
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, previous[0])
        signal.signal(signal.SIGINT, previous[1])

    assert stop.is_set()
