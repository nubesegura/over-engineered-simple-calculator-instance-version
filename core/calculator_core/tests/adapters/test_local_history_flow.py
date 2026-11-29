"""Task 4.1: local end-to-end flow, POST a calculation then read it from the history."""

import json

from calculator_core.adapters.inbound.queue.handler import HistoryMessageHandler
from calculator_core.adapters.outbound.in_memory.queue import InMemoryEventQueue
from calculator_core.adapters.outbound.in_memory.repository import InMemoryCalculationRepository
from calculator_core.application.use_cases.record_calculation import RecordCalculation
from tests.adapters.conftest import HarnessFactory


def test_post_then_history_shows_the_calculation_with_the_same_correlation_id(
    make_harness: HarnessFactory,
) -> None:
    queue = InMemoryEventQueue()
    repository = InMemoryCalculationRepository()
    harness = make_harness(environment="local", publisher=queue, repository=repository)
    handler = HistoryMessageHandler(RecordCalculation(repository))

    response = harness.client.post("/api/instance/v1/add", json={"a": 1, "b": 2})
    assert response.status_code == 200
    published = json.loads(queue.bodies[0])["detail"]["correlation_id"]
    assert harness.client.get("/api/instance/v1/history").json()["items"] == []

    assert queue.deliver(handler.handle) == 1

    items = harness.client.get("/api/instance/v1/history").json()["items"]
    assert [item["calculation_id"] for item in items] == [response.json()["calculation_id"]]
    assert items[0]["result"] == "3"
    stored = next(iter(repository.calculations.values()))
    assert stored.correlation_id == published


def test_a_failed_message_stays_queued_for_redelivery() -> None:
    queue = InMemoryEventQueue()
    queue.bodies.append("{broken")
    handler = HistoryMessageHandler(RecordCalculation(InMemoryCalculationRepository()))

    assert queue.deliver(handler.handle) == 0
    assert queue.bodies == ["{broken"]
