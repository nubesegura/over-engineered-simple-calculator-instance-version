"""Worker loop (task 6.2): receive, delete on success, sign of life, drain."""

import json
import logging
import threading
from collections.abc import Callable, Iterator
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from calculator_aws.adapters.outbound.autoscaling_lifecycle import NoActiveLifecycleActionError
from calculator_aws.adapters.outbound.sqs_queue import QueueMessage, SqsQueue
from calculator_aws.worker.alive import AliveReporter
from calculator_aws.worker.loop import WorkerLoop
from calculator_core.adapters.outbound.in_memory.repository import InMemoryCalculationRepository
from calculator_core.config.container import build_container
from calculator_core.config.settings import Settings

Script = list[list[QueueMessage] | Exception]


class ScriptedQueue:
    """Returns the scripted receives in order, then asks the loop to stop."""

    def __init__(self, script: Script, stop: threading.Event) -> None:
        self._script = script
        self._stop = stop
        self.deleted: list[str] = []
        self.delete_error: Exception | None = None
        self.on_receive: Callable[[], None] = lambda: None

    def receive(self) -> list[QueueMessage]:
        self.on_receive()
        if not self._script:
            self._stop.set()
            return []
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def delete(self, message: QueueMessage) -> None:
        if self.delete_error is not None:
            raise self.delete_error
        self.deleted.append(message.body)


class StubMetadata:
    def __init__(self) -> None:
        self.states: list[str | None] = []
        self.instance: str | None = "i-1"

    def instance_id(self) -> str | None:
        return self.instance

    def target_lifecycle_state(self) -> str | None:
        return self.states.pop(0) if self.states else "InService"


class RecordingLifecycle:
    def __init__(self, error: Exception | None = None, failures: int | None = None) -> None:
        self.error = error
        self.failures = failures  # None: every call fails with `error`
        self.completed: list[str] = []

    def complete(self, instance_id: str) -> None:
        self.completed.append(instance_id)
        if self.error is not None and (
            self.failures is None or len(self.completed) <= self.failures
        ):
            raise self.error


class Harness:
    def __init__(self, script: Script) -> None:
        self.stop = threading.Event()
        self.queue = ScriptedQueue(script, self.stop)
        self.metadata = StubMetadata()
        self.lifecycle = RecordingLifecycle()
        self.beats = 0
        self.waits: list[float] = []
        self.pauses: list[float] = []
        self.pause: Callable[[float], object] = self.pauses.append
        self.handle: Callable[[str], bool] = lambda body: body != "bad"
        self.beat: Callable[[], None] = self._count_beat
        self.clock_value = 0.0
        self.drain_budget = 45.0
        self.alive = AliveReporter(clock=lambda: self.clock_value)

    def _count_beat(self) -> None:
        self.beats += 1

    def loop(self) -> WorkerLoop:
        return WorkerLoop(
            queue=self.queue,
            handle=self.handle,
            beat=self.beat,
            lifecycle=self.lifecycle,
            metadata=self.metadata,
            stop=self.stop,
            alive=self.alive,
            clock=lambda: self.clock_value,
            wait=self.waits.append,
            pause=self.pause,
            drain_budget=self.drain_budget,
        )


def stopping_handler(stop: threading.Event) -> Callable[[str], bool]:
    def handle(body: str) -> bool:
        stop.set()
        return True

    return handle


def message(body: str) -> QueueMessage:
    return QueueMessage(receipt_handle=f"r-{body}", body=body)


def test_success_deletes_and_failure_leaves_the_message() -> None:
    harness = Harness([[message("ok"), message("bad"), message("ok2")]])

    harness.loop().run()

    assert harness.queue.deleted == ["ok", "ok2"]


def test_receive_errors_back_off_and_the_heartbeat_keeps_being_written() -> None:
    harness = Harness([OSError("down"), OSError("down"), OSError("down"), [message("ok")]])

    harness.loop().run()

    assert harness.waits == [1.0, 2.0, 4.0]
    assert harness.beats == 5
    assert harness.queue.deleted == ["ok"]


def test_backoff_is_capped() -> None:
    harness = Harness([OSError("down")] * 8)

    harness.loop().run()

    assert max(harness.waits) == 30.0


def test_heartbeat_failure_does_not_stop_the_loop(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([[message("ok")]])

    def failing_beat() -> None:
        raise PermissionError

    harness.beat = failing_beat
    with caplog.at_level(logging.ERROR):
        harness.loop().run()

    assert harness.queue.deleted == ["ok"]
    assert "Heartbeat failed" in caplog.text


def test_delete_failure_is_logged_and_the_loop_goes_on(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([[message("a"), message("b")]])
    harness.queue.delete_error = OSError("down")
    harness.metadata.states = ["InService", "Terminated"]

    with caplog.at_level(logging.ERROR):
        harness.loop().run()

    assert caplog.text.count("Delete failed") == 2
    assert harness.lifecycle.completed == ["i-1"]


def test_alive_line_is_emitted_every_interval(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([[], [], [], []])
    turns = iter([0.0, 10.0, 61.0, 70.0, 130.0])
    harness.alive = AliveReporter(clock=lambda: next(turns))

    with caplog.at_level(logging.INFO, logger="calculator_aws.worker.alive"):
        harness.loop().run()

    assert [r.getMessage() for r in caplog.records].count("alive") == 3


def test_stop_during_a_batch_finishes_it_within_the_budget() -> None:
    harness = Harness([[message("a"), message("b"), message("c")]])
    harness.handle = stopping_handler(harness.stop)
    harness.metadata.states = ["InService", "Terminated"]

    harness.loop().run()

    assert harness.queue.deleted == ["a", "b", "c"]
    assert harness.lifecycle.completed == ["i-1"]


def test_stop_during_a_batch_leaves_the_rest_visible_after_the_budget() -> None:
    harness = Harness([[message("a"), message("b"), message("c")]])
    harness.drain_budget = 0.0
    harness.handle = stopping_handler(harness.stop)
    harness.metadata.states = ["InService", "Terminated"]

    harness.loop().run()

    assert harness.queue.deleted == ["a"]
    assert harness.lifecycle.completed == ["i-1"]


def test_terminated_state_stops_polling_and_completes_the_hook_once() -> None:
    harness = Harness([[message("a")], [message("never")]])
    harness.metadata.states = ["InService", "Terminated"]

    def advance_clock() -> None:
        harness.clock_value += 10.0

    harness.queue.on_receive = advance_clock
    harness.loop().run()

    assert harness.queue.deleted == ["a"]
    assert harness.lifecycle.completed == ["i-1"]


def test_metadata_is_not_polled_more_often_than_every_five_seconds() -> None:
    harness = Harness([[], [], [], []])
    # One read by the polling and one by the completion after the stop.
    harness.metadata.states = ["InService", "InService", "Terminated"]

    harness.loop().run()

    assert harness.metadata.states == ["Terminated"]


def test_lifecycle_failure_is_logged_and_ignored(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([])
    harness.metadata.states = ["Terminated"]
    harness.lifecycle = RecordingLifecycle(OSError("no"))

    with caplog.at_level(logging.ERROR):
        harness.loop().run()

    assert len(harness.lifecycle.completed) == 18
    assert caplog.text.count("Lifecycle action not completed") == 1


def test_unknown_instance_id_skips_the_call(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([])
    harness.metadata.states = ["Terminated"]
    harness.metadata.instance = None

    with caplog.at_level(logging.ERROR):
        harness.loop().run()

    assert harness.lifecycle.completed == []
    assert "instance id unavailable" in caplog.text


def test_an_action_that_is_not_active_yet_is_retried_until_it_completes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = Harness([[message("never")]])
    harness.metadata.states = ["Terminated"]
    harness.lifecycle = RecordingLifecycle(NoActiveLifecycleActionError(), failures=6)

    with caplog.at_level(logging.INFO):
        harness.loop().run()

    assert harness.queue.deleted == []
    assert len(harness.lifecycle.completed) == 7
    assert harness.pauses == [10.0] + [5.0] * 6
    assert "Lifecycle action completed" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_an_action_that_never_becomes_active_ends_in_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = Harness([])
    harness.metadata.states = ["Terminated"]
    harness.lifecycle = RecordingLifecycle(NoActiveLifecycleActionError())

    with caplog.at_level(logging.WARNING):
        harness.loop().run()

    assert len(harness.lifecycle.completed) == 18
    assert sum(harness.pauses[1:]) < 90
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


@pytest.mark.parametrize(("state", "calls"), [("InService", 0), (None, 1)])
def test_a_stop_without_an_announced_termination_never_waits(
    state: str | None, calls: int, caplog: pytest.LogCaptureFixture
) -> None:
    harness = Harness([])
    harness.stop.set()
    harness.metadata.states = [state]
    harness.lifecycle = RecordingLifecycle(NoActiveLifecycleActionError())

    with caplog.at_level(logging.ERROR):
        harness.loop().run()

    assert len(harness.lifecycle.completed) == calls
    assert harness.pauses == []
    assert caplog.records == []


def test_the_drain_line_is_written_and_flushed_before_the_call(
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = Harness([])
    harness.metadata.states = ["Terminated"]
    seen: list[tuple[list[float], bool]] = []

    def complete(instance_id: str) -> None:
        seen.append((list(harness.pauses), "Drain finished, completing" in caplog.text))

    harness.lifecycle.complete = complete  # type: ignore[method-assign]

    with caplog.at_level(logging.INFO):
        harness.loop().run()

    assert seen == [([10.0], True)]


def test_the_flush_wait_is_skipped_when_the_hook_time_is_almost_over() -> None:
    harness = Harness([[message("slow")]])
    harness.metadata.states = ["InService", "Terminated"]

    def slow_handle(body: str) -> bool:
        harness.stop.set()
        harness.clock_value += 76.0  # 14 of the 90 seconds are left
        return True

    harness.handle = slow_handle

    harness.loop().run()

    assert harness.pauses == []
    assert harness.lifecycle.completed == ["i-1"]


def test_a_stop_signal_before_the_poll_sees_the_termination_still_retries() -> None:
    harness = Harness([])
    harness.stop.set()
    harness.metadata.states = ["Terminated"]
    harness.lifecycle = RecordingLifecycle(NoActiveLifecycleActionError(), failures=2)

    harness.loop().run()

    assert len(harness.lifecycle.completed) == 3


def test_a_failed_instance_id_read_is_retried() -> None:
    harness = Harness([])
    harness.metadata.states = ["Terminated"]
    reads = iter([None, "i-1"])
    harness.metadata.instance_id = lambda: next(reads)  # type: ignore[method-assign]

    harness.loop().run()

    assert harness.lifecycle.completed == ["i-1"]


def test_the_time_limit_ends_the_retries(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([])
    harness.metadata.states = ["Terminated"]
    harness.lifecycle = RecordingLifecycle(NoActiveLifecycleActionError())

    def pause(seconds: float) -> None:
        harness.clock_value += 30.0

    harness.pause = pause

    harness.loop().run()

    assert len(harness.lifecycle.completed) == 4


def test_a_final_failure_names_the_aws_error_code(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([])
    harness.metadata.states = ["Terminated"]
    denied = ClientError({"Error": {"Code": "AccessDenied"}}, "CompleteLifecycleAction")
    harness.lifecycle = RecordingLifecycle(denied)

    with caplog.at_level(logging.ERROR):
        harness.loop().run()

    (record,) = caplog.records
    assert record.code == "AccessDenied"  # type: ignore[attr-defined]


# --- With a real queue (moto) and the real handler -------------------------------------

DETAIL = {
    "schema_version": "1.0",
    "calculation_id": "12345678-1234-5678-1234-567812345678",
    "operation": "add",
    "operand_a": "1.5",
    "operand_b": "2",
    "result": "3.5",
    "occurred_at": "2026-01-01T12:00:00+00:00",
    "correlation_id": "corr-1",
}
BODY = json.dumps(
    {"source": "calculator.core", "detail-type": "CalculationPerformed", "detail": DETAIL}
)


@pytest.fixture
def sqs_queue() -> Iterator[tuple[Any, str]]:
    with mock_aws():
        client = boto3.client("sqs", region_name="us-east-2")
        queue = client.create_queue(QueueName="history", Attributes={"VisibilityTimeout": "0"})
        yield client, queue["QueueUrl"]


def _real_loop(
    client: Any, url: str, handle: Callable[[str], bool], stop: threading.Event
) -> WorkerLoop:
    return WorkerLoop(
        queue=SqsQueue(client, url),
        handle=handle,
        beat=lambda: None,
        lifecycle=RecordingLifecycle(),
        metadata=StubMetadata(),
        stop=stop,
    )


def _queued(client: Any, url: str) -> str:
    attributes = client.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    return str(attributes["ApproximateNumberOfMessages"])


def test_failed_message_reappears_and_is_deleted_once_it_succeeds(
    sqs_queue: tuple[Any, str],
) -> None:
    client, url = sqs_queue
    client.send_message(QueueUrl=url, MessageBody="payload")
    stop = threading.Event()
    outcomes = iter([False, True])

    def handle(body: str) -> bool:
        result = next(outcomes)
        if result:
            stop.set()
        return result

    _real_loop(client, url, handle, stop).run()

    assert _queued(client, url) == "0"


def test_duplicate_delivery_leaves_one_record(sqs_queue: tuple[Any, str]) -> None:
    client, url = sqs_queue
    repository = InMemoryCalculationRepository()
    container = build_container(Settings(), repository=repository)
    client.send_message(QueueUrl=url, MessageBody=BODY)
    client.send_message(QueueUrl=url, MessageBody=BODY)
    stop = threading.Event()
    seen: list[bool] = []

    def handle(body: str) -> bool:
        seen.append(container.history_message_handler.handle(body))
        if len(seen) == 2:
            stop.set()
        return seen[-1]

    _real_loop(client, url, handle, stop).run()

    assert seen == [True, True]
    assert len(repository.calculations) == 1
