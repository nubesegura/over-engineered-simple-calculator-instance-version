"""History worker loop: long polling, delete on success, sign of life and drain.

The loop depends on small protocols only; the composition root passes the SQS, Auto Scaling
and metadata adapters. A turn never raises: receive errors back off (the sign of life keeps
being written, so a lost outbound path does not get the instance replaced), a failed message
stays in the queue for redrive. On a stop request (SIGTERM or the target lifecycle state
`Terminated`) the loop stops polling and finishes the messages it already holds within a budget
(the rest stay visible, never lost). It then completes the lifecycle hook. The target state turns
`Terminated` while the load balancer still drains the target, before the action is active, so the
call is retried for a bounded time. A stop without a termination never waits.
"""

import logging
import threading
import time
from collections.abc import Callable
from typing import Protocol

from calculator_aws.adapters.outbound.autoscaling_lifecycle import NoActiveLifecycleActionError
from calculator_aws.adapters.outbound.instance_metadata import TERMINATED_STATE
from calculator_aws.adapters.outbound.sqs_queue import QueueMessage
from calculator_aws.worker.alive import AliveReporter

BACKOFF_BASE_SECONDS = 1.0
BACKOFF_MAX_SECONDS = 30.0
METADATA_CHECK_INTERVAL_SECONDS = 5.0
# The termination hook lasts 90 s: up to 20 s for the receive in progress, this budget for
# the held messages and a few seconds to complete the action.
DRAIN_BUDGET_SECONDS = 45.0
# The action exists only after the 30 s target drain: keep asking for up to 90 s.
COMPLETION_BUDGET_SECONDS = 90.0
COMPLETION_RETRY_SECONDS = 5.0
COMPLETION_MAX_ATTEMPTS = int(COMPLETION_BUDGET_SECONDS / COMPLETION_RETRY_SECONDS)

logger = logging.getLogger(__name__)


class MessageQueue(Protocol):
    def receive(self) -> list[QueueMessage]: ...

    def delete(self, message: QueueMessage) -> None: ...


class LifecycleCompleter(Protocol):
    def complete(self, instance_id: str) -> None: ...


class Metadata(Protocol):
    def instance_id(self) -> str | None: ...

    def target_lifecycle_state(self) -> str | None: ...


class WorkerLoop:
    def __init__(
        self,
        *,
        queue: MessageQueue,
        handle: Callable[[str], bool],
        beat: Callable[[], None],
        lifecycle: LifecycleCompleter,
        metadata: Metadata,
        stop: threading.Event,
        alive: AliveReporter | None = None,
        clock: Callable[[], float] = time.monotonic,
        wait: Callable[[float], object] | None = None,
        pause: Callable[[float], object] = time.sleep,
        drain_budget: float = DRAIN_BUDGET_SECONDS,
    ) -> None:
        self._queue = queue
        self._handle = handle
        self._beat = beat
        self._lifecycle = lifecycle
        self._metadata = metadata
        self._stop = stop
        self._alive = alive or AliveReporter()
        self._clock = clock
        self._wait = wait or stop.wait
        # `stop.wait` returns at once after a stop request, so the retries need their own sleep.
        self._pause = pause
        self._termination_announced = False
        self._drain_budget = drain_budget
        self._failures = 0
        self._last_metadata_check: float | None = None
        self._drain_started: float | None = None

    def run(self) -> None:
        """Poll until a stop is requested, then drain and complete the lifecycle action."""
        logger.info("Worker started")
        while not self._stop_requested():
            self._turn()
        self._complete_lifecycle()
        logger.info("Worker stopped")

    def _turn(self) -> None:
        self._show_life()
        try:
            messages = self._queue.receive()
        except Exception as error:  # noqa: BLE001 - any receive error must only back off
            self._failures += 1
            logger.error("Receive failed", extra={"error_type": type(error).__name__})
            self._wait(min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (self._failures - 1)))
            return
        self._failures = 0
        for message in messages:
            if self._over_drain_budget():
                logger.warning("Drain budget reached, messages left in the queue")
                return
            if self._handle(message.body):
                self._delete(message)

    def _show_life(self) -> None:
        try:
            self._beat()
        except Exception as error:  # noqa: BLE001 - a failed beat must not stop the loop
            logger.error("Heartbeat failed", extra={"error_type": type(error).__name__})
        self._alive.report_if_due()

    def _delete(self, message: QueueMessage) -> None:
        try:
            self._queue.delete(message)
        except Exception as error:  # noqa: BLE001 - a failed delete must not stop the loop
            # The message reappears and the idempotent write reports a duplicate.
            logger.error("Delete failed", extra={"error_type": type(error).__name__})

    def _stop_requested(self) -> bool:
        if not self._stop.is_set() and self._target_is_terminated():
            self._termination_announced = True
            self._stop.set()
        return self._stop.is_set()

    def _target_is_terminated(self) -> bool:
        now = self._clock()
        last = self._last_metadata_check
        if last is not None and now - last < METADATA_CHECK_INTERVAL_SECONDS:
            return False
        self._last_metadata_check = now
        return self._metadata.target_lifecycle_state() == TERMINATED_STATE

    def _over_drain_budget(self) -> bool:
        if not self._stop.is_set():
            return False
        now = self._clock()
        if self._drain_started is None:
            self._drain_started = now
        return now - self._drain_started >= self._drain_budget

    def _complete_lifecycle(self) -> None:
        if not self._termination_announced:
            state = self._metadata.target_lifecycle_state()
            if state is not None and state != TERMINATED_STATE:
                logger.info("No termination, no lifecycle action to complete")
                return
        instance_id = self._metadata.instance_id()
        if instance_id is None:
            logger.error("Lifecycle action not completed: instance id unavailable")
            return
        # A stop asked by the service manager is not delayed: one attempt only.
        attempts = COMPLETION_MAX_ATTEMPTS if self._termination_announced else 1
        failure = self._try_to_complete(instance_id, attempts)
        if failure is None:
            logger.info("Lifecycle action completed")
        elif isinstance(failure, NoActiveLifecycleActionError):
            logger.warning("No active lifecycle action to complete")
        else:
            logger.error(
                "Lifecycle action not completed", extra={"error_type": type(failure).__name__}
            )

    def _try_to_complete(self, instance_id: str, attempts: int) -> Exception | None:
        """Call until it succeeds, within `attempts` and the budget; return the last failure."""
        deadline = self._clock() + COMPLETION_BUDGET_SECONDS
        failure: Exception | None = None
        for attempt in range(attempts):
            if attempt:
                if self._clock() >= deadline:
                    break
                self._pause(COMPLETION_RETRY_SECONDS)
                self._show_life()
            try:
                self._lifecycle.complete(instance_id)
            except Exception as error:  # noqa: BLE001 - retried, then reported by the caller
                failure = error
            else:
                return None
        return failure
