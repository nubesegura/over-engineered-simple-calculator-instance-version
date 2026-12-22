"""Worker loop edge cases (task 7.3): empty receive, receive error, drain with nothing in flight."""

import logging

import pytest

from tests.worker.test_loop import Harness, message


def test_empty_receives_handle_nothing_delete_nothing_and_do_not_back_off() -> None:
    harness = Harness([[], [], []])
    handled: list[str] = []

    def handle(body: str) -> bool:
        handled.append(body)
        return True

    harness.handle = handle

    harness.loop().run()

    assert handled == []
    assert harness.queue.deleted == []
    assert harness.waits == []
    assert harness.beats == 4  # three scripted receives plus the one that stops the loop


def test_a_successful_receive_resets_the_backoff() -> None:
    harness = Harness([OSError("down"), [], OSError("down")])

    harness.loop().run()

    assert harness.waits == [1.0, 1.0]


def test_a_receive_error_is_logged_with_its_type_only(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([RuntimeError("secret-queue-url-marker")])

    with caplog.at_level(logging.ERROR, logger="calculator_aws.worker.loop"):
        harness.loop().run()

    (record,) = [r for r in caplog.records if r.getMessage() == "Receive failed"]
    assert record.error_type == "RuntimeError"  # type: ignore[attr-defined]
    assert "secret-queue-url-marker" not in caplog.text


def test_stop_before_the_first_turn_drains_nothing_and_completes_the_hook_once() -> None:
    harness = Harness([[message("never")]])
    harness.stop.set()
    harness.metadata.states = ["Terminated"]

    harness.loop().run()

    assert harness.beats == 0
    assert harness.queue.deleted == []
    assert harness.lifecycle.completed == ["i-1"]


def test_a_stop_during_a_failing_receive_still_ends_and_completes_the_hook() -> None:
    harness = Harness([OSError("down")])
    harness.queue.on_receive = harness.stop.set
    harness.metadata.states = ["InService", "Terminated"]

    harness.loop().run()

    assert harness.waits == [1.0]
    assert harness.lifecycle.completed == ["i-1"]


def test_stop_with_a_batch_in_flight_and_a_failing_message_leaves_it_in_the_queue() -> None:
    harness = Harness([[message("a"), message("bad")]])
    harness.queue.on_receive = harness.stop.set
    harness.metadata.states = ["InService", "Terminated"]

    harness.loop().run()

    assert harness.queue.deleted == ["a"]
    assert harness.lifecycle.completed == ["i-1"]
