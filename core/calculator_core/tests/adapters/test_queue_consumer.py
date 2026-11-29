"""Task 4.1: the queue message handler (Requirements 3.3, 3.4, 3.5, 5.5, 9.2)."""

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from calculator_core.adapters.inbound.queue.handler import HistoryMessageHandler
from calculator_core.adapters.outbound.in_memory.repository import InMemoryCalculationRepository
from calculator_core.application.use_cases.record_calculation import RecordCalculation
from calculator_core.config.logging import configure_logging
from tests.fakes import FailingRepository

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


def envelope(**changes: Any) -> str:
    body: dict[str, Any] = {
        "version": "0",
        "source": "calculator.core",
        "detail-type": "CalculationPerformed",
        "detail": dict(DETAIL),
    }
    body.update(changes)
    return json.dumps(body)


def with_detail(**changes: Any) -> str:
    return envelope(detail={**DETAIL, **changes})


@pytest.fixture
def logs() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = configure_logging("INFO", stream)
    yield stream
    logging.getLogger().removeHandler(handler)
    logging.getLogger("calculator_core").setLevel(logging.NOTSET)


def lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line]


def outcomes(stream: io.StringIO) -> list[str]:
    return [line["outcome"] for line in lines(stream) if "outcome" in line]


@pytest.fixture
def repository() -> InMemoryCalculationRepository:
    return InMemoryCalculationRepository()


@pytest.fixture
def handler(repository: InMemoryCalculationRepository) -> HistoryMessageHandler:
    return HistoryMessageHandler(RecordCalculation(repository))


def test_valid_message_is_stored_and_logged(
    handler: HistoryMessageHandler, repository: InMemoryCalculationRepository, logs: io.StringIO
) -> None:
    assert handler.handle(envelope()) is True

    saved = repository.calculations[DETAIL["calculation_id"]]
    assert str(saved.result) == "3.5"
    assert saved.correlation_id == "corr-1"
    entries = lines(logs)
    assert entries[0]["message"] == "Processing message"
    assert entries[0]["correlation_id"] == "corr-1"
    assert outcomes(logs) == ["stored"]
    assert [e for e in entries if "outcome" in e][0]["correlation_id"] == "corr-1"


def test_same_message_twice_keeps_one_record_and_logs_duplicate(
    handler: HistoryMessageHandler, repository: InMemoryCalculationRepository, logs: io.StringIO
) -> None:
    assert handler.handle(envelope()) is True
    assert handler.handle(envelope()) is True

    assert len(repository.calculations) == 1
    assert outcomes(logs) == ["stored", "duplicate"]


@pytest.mark.parametrize(
    "body",
    [
        "{not json",
        "",
        "[]",
        "null",
        pytest.param("[" * 100000, id="deeply-nested-array"),
        envelope(source="calculator.errors"),
        envelope(source=None),
        envelope(**{"detail-type": "Other"}),
        envelope(detail=None),
        envelope(detail=[]),
        with_detail(schema_version="2.0"),
        with_detail(schema_version=1.0),
        with_detail(extra_field="x"),
        with_detail(operation="pow"),
        with_detail(calculation_id="not-a-uuid"),
        with_detail(operand_a=1.5),
        with_detail(operand_a="abc"),
        with_detail(operand_a="1e5"),
        with_detail(operand_a="9" * 5000),
        with_detail(result="NaN"),
        with_detail(occurred_at="yesterday"),
        with_detail(occurred_at="2026-01-01T12:00:00"),
        with_detail(correlation_id=""),
        with_detail(correlation_id="c" * 129),
        with_detail(correlation_id=5),
        "x" * 100_000,
    ],
)
def test_invalid_message_fails_and_is_logged(
    body: str,
    handler: HistoryMessageHandler,
    repository: InMemoryCalculationRepository,
    logs: io.StringIO,
) -> None:
    assert handler.handle(body) is False

    assert repository.calculations == {}
    assert outcomes(logs) == ["failed"]


def test_missing_field_fails(handler: HistoryMessageHandler, logs: io.StringIO) -> None:
    detail = {key: value for key, value in DETAIL.items() if key != "result"}

    assert handler.handle(envelope(detail=detail)) is False
    assert outcomes(logs) == ["failed"]


def test_storage_failure_fails_without_leaking_text(logs: io.StringIO) -> None:
    handler = HistoryMessageHandler(RecordCalculation(FailingRepository()))

    assert handler.handle(envelope()) is False

    assert outcomes(logs) == ["failed"]
    assert "table is down" not in logs.getvalue()
    failed = [e for e in lines(logs) if e.get("outcome") == "failed"][0]
    assert failed["correlation_id"] == "corr-1"
    assert failed["error_type"] == "InfrastructureError"


def test_invalid_message_log_never_echoes_the_body(
    handler: HistoryMessageHandler, logs: io.StringIO
) -> None:
    handler.handle(with_detail(operation="secret-probe-text"))

    assert "secret-probe-text" not in logs.getvalue()
