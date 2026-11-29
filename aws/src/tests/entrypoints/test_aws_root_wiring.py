"""Composition root with tracing on and off, and no-leak checks at entry-point level (task 7.3).

Requirements 9.3 and 9.7; S-04. Request logs may carry the two operands by design (the body of
a calculation), but never headers, the bearer token or token claims; spans carry none of them.
"""

import json
import logging
from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from calculator_aws.adapters.outbound.dynamodb_repository import DynamoDbCalculationRepository
from calculator_aws.adapters.outbound.eventbridge import EventBridgePublisher
from calculator_aws.config import aws_root
from calculator_aws.config.aws_root import load_api_runtime, load_worker_runtime
from calculator_aws.config.logging_setup import setup_logging
from calculator_aws.config.tracing import Tracing, TracingSettings
from calculator_aws.config.tracing_instrumentation import (
    ALLOWED_ATTRIBUTES,
    OP_HISTORY_READ,
    OP_PUT_EVENTS,
    OP_REQUEST,
    OP_TOKEN_CHECK,
)
from calculator_core.config.http_app import create_http_app
from calculator_core.domain.errors import AuthenticationError
from tests.entrypoints.conftest import APP_CLIENT_ID, BUS, INDEX, TABLE

TOKEN = "tok-secret-marker-123"  # noqa: S105 - a fake token
CLAIM_VALUE = "claim-subject-marker"
QUERY_MARKER = "query-marker"
HEADER_MARKER = "header-marker"


class StubVerifier:
    def __init__(self, user_pool_id: str, region: str) -> None:
        pass

    def verify(self, token: str) -> dict[str, Any]:
        if token != TOKEN:
            raise AuthenticationError(f"provider says bad token {token}")
        return {"token_use": "id", "aud": APP_CLIENT_ID, "sub": CLAIM_VALUE}


@pytest.fixture
def aws() -> Iterator[None]:
    with mock_aws():
        boto3.client("events", region_name="us-east-2").create_event_bus(Name=BUS)
        boto3.client("dynamodb", region_name="us-east-2").create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "record_type", "AttributeType": "S"},
                {"AttributeName": "occurred_at_id", "AttributeType": "S"},
            ],
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": INDEX,
                    "KeySchema": [
                        {"AttributeName": "record_type", "KeyType": "HASH"},
                        {"AttributeName": "occurred_at_id", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )
        yield


@pytest.fixture(autouse=True)
def stub_verifier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aws_root, "CognitoTokenVerifier", StubVerifier)


AUTH = {"Authorization": f"Bearer {TOKEN}", "X-Custom": HEADER_MARKER, "Cookie": HEADER_MARKER}


def _traced_client(env: dict[str, str]) -> tuple[TestClient, Tracing, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    tracing = Tracing(TracingSettings(1.0), exporter)
    app = create_http_app(load_api_runtime(env, tracing).container)
    return TestClient(tracing.wrap_app(app)), tracing, exporter


# --- Tracing on and off in the composition root ------------------------------------------


def test_without_tracing_the_container_holds_the_plain_adapters(
    env: dict[str, str], aws: None
) -> None:
    container = load_api_runtime(env).container

    assert type(container.repository) is DynamoDbCalculationRepository
    assert type(container.event_publisher) is EventBridgePublisher
    assert type(container.token_verifier) is StubVerifier


def test_with_tracing_the_container_holds_wrapped_adapters_and_the_worker_stays_plain(
    env: dict[str, str], aws: None
) -> None:
    tracing = Tracing(TracingSettings(1.0), InMemorySpanExporter())

    container = load_api_runtime(env, tracing).container

    assert type(container.repository) is not DynamoDbCalculationRepository
    assert type(container.event_publisher) is not EventBridgePublisher
    assert type(container.token_verifier) is not StubVerifier
    assert type(load_worker_runtime(env).container.repository) is DynamoDbCalculationRepository


def test_traced_requests_over_the_real_adapters_hold_no_request_data(
    env: dict[str, str], aws: None
) -> None:
    client, tracing, exporter = _traced_client(env)

    post = client.post("/api/instance/v1/add", json={"a": 1, "b": 2}, headers=AUTH)
    history = client.get(f"/api/instance/v1/history?cursor={QUERY_MARKER}", headers=AUTH)

    assert post.status_code == 200
    assert history.status_code == 400
    assert tracing.flush()
    spans = exporter.get_finished_spans()
    operations = {str((s.attributes or {})["operation.name"]) for s in spans}
    assert {OP_REQUEST, OP_TOKEN_CHECK, OP_PUT_EVENTS} <= operations
    for span in spans:
        assert set(span.attributes or {}) <= ALLOWED_ATTRIBUTES
        rendered = span.name + repr(dict(span.attributes or {}))
        for marker in (TOKEN, CLAIM_VALUE, QUERY_MARKER, HEADER_MARKER, APP_CLIENT_ID):
            assert marker not in rendered


def test_a_history_read_through_the_traced_root_gives_a_history_span(
    env: dict[str, str], aws: None
) -> None:
    client, tracing, exporter = _traced_client(env)

    assert client.get("/api/instance/v1/history", headers=AUTH).status_code == 200

    assert tracing.flush()
    spans = exporter.get_finished_spans()
    operations = {str((s.attributes or {})["operation.name"]) for s in spans}
    assert OP_HISTORY_READ in operations


# --- No leak in logs at entry-point level ---------------------------------------------------


def _all_log_text(caplog: pytest.LogCaptureFixture, out: str) -> str:
    records = [json.dumps(r.__dict__, default=str) for r in caplog.records]
    return caplog.text + "\n".join(records) + out


def _assert_clean(text: str) -> None:
    for marker in (CLAIM_VALUE, HEADER_MARKER, "Authorization", "Bearer", "token_use"):
        assert marker not in text


def test_logs_of_ok_rejected_and_unauthorized_requests_hold_no_token_header_or_claim(
    env: dict[str, str],
    aws: None,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("DEBUG")
    caplog.set_level(logging.DEBUG)
    client = TestClient(create_http_app(load_api_runtime(env).container))
    bad_token = f"{TOKEN}-rejected"

    ok = client.post("/api/instance/v1/add", json={"a": 1, "b": 2}, headers=AUTH)
    invalid = client.post("/api/instance/v1/add", content="{not json", headers=AUTH)
    unauthorized = client.post(
        "/api/instance/v1/add",
        json={"a": 1, "b": 2},
        headers={"Authorization": f"Bearer {bad_token}", "X-Custom": HEADER_MARKER},
    )
    history = client.get("/api/instance/v1/history", headers=AUTH)

    assert (ok.status_code, invalid.status_code, unauthorized.status_code) == (200, 400, 401)
    assert history.status_code == 200
    text = _all_log_text(caplog, capsys.readouterr().out)
    assert "Request unauthorized: UNAUTHORIZED" in text
    assert "provider says bad token" not in text
    assert TOKEN not in text
    _assert_clean(text)


def test_an_infrastructure_failure_answers_500_and_logs_only_the_error_type(
    env: dict[str, str],
    aws: None,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_logging("DEBUG")
    caplog.set_level(logging.DEBUG)
    boto3.client("dynamodb", region_name="us-east-2").delete_table(TableName=TABLE)
    client = TestClient(create_http_app(load_api_runtime(env).container))

    response = client.get("/api/instance/v1/history", headers=AUTH)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    text = _all_log_text(caplog, capsys.readouterr().out)
    assert "Internal error while processing request" in text
    assert "InfrastructureError" in text
    assert "ResourceNotFoundException" not in text
    assert TOKEN not in text
    _assert_clean(text)


def test_worker_logs_of_a_malformed_message_do_not_echo_the_body(
    env: dict[str, str], aws: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    handler = load_worker_runtime(env).container.history_message_handler

    assert handler.handle('{"detail": "worker-body-marker"') is False

    assert "Message processing failed" in caplog.text
    assert "worker-body-marker" not in caplog.text
