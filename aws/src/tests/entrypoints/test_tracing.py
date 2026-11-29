"""Prod-only tracing of the API process (task 7.1, Requirements 9.7 and 9.3)."""

from collections.abc import Sequence
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from calculator_aws.config.tracing import Tracing, TracingSettings, setup_tracing
from calculator_aws.config.tracing_instrumentation import (
    ALLOWED_ATTRIBUTES,
    OP_HISTORY_READ,
    OP_PUT_EVENTS,
    OP_REQUEST,
    OP_TOKEN_CHECK,
)
from calculator_aws.entrypoints import api
from calculator_core.adapters.outbound.in_memory.publisher import InMemoryEventPublisher
from calculator_core.adapters.outbound.in_memory.repository import InMemoryCalculationRepository
from calculator_core.adapters.outbound.in_memory.token_verifier import LocalTokenVerifier
from calculator_core.config.container import build_container
from calculator_core.config.http_app import create_http_app
from calculator_core.config.settings import Settings
from calculator_core.domain.errors import AuthenticationError, ConfigurationError

CLIENT_ID = "app-client-test"
SECRET_TOKEN = "secret-token-value-123"  # noqa: S105 - a fake token
BODY = '{"a": "7.5", "b": "secret-operand-marker"}'
VALID_BODY = '{"a": "7.5", "b": "2"}'
QUERY_VALUE = "query-value-marker"
TRACE_ID = "5759e988bd862e3fe1be46a994272793"
ALB_HEADER = "Root=1-5759e988-bd862e3fe1be46a994272793"
PROD_ENV = {"ENVIRONMENT": "prod"}


class FailingExporter(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        raise ConnectionError("collector unreachable")


class RejectingVerifier:
    def verify(self, token: str) -> dict[str, Any]:
        raise AuthenticationError("Unauthorized.")


class Harness:
    def __init__(self, exporter: SpanExporter, verifier: Any = None) -> None:
        self.memory = exporter
        self.publisher = InMemoryEventPublisher()
        self.tracing = Tracing(TracingSettings(1.0), exporter)
        settings = Settings(cognito_app_client_id=CLIENT_ID)
        container = build_container(
            settings,
            event_publisher=self.tracing.wrap_event_publisher(self.publisher),
            repository=self.tracing.wrap_repository(InMemoryCalculationRepository()),
            token_verifier=self.tracing.wrap_token_verifier(
                verifier or LocalTokenVerifier(CLIENT_ID)
            ),
        )
        self.client = TestClient(self.tracing.wrap_app(create_http_app(container)))

    def spans(self) -> list[ReadableSpan]:
        assert self.tracing.flush()
        assert isinstance(self.memory, InMemorySpanExporter)
        return list(self.memory.get_finished_spans())


@pytest.fixture
def harness() -> Harness:
    return Harness(InMemorySpanExporter())


def _by_operation(spans: list[ReadableSpan]) -> dict[str, ReadableSpan]:
    return {str(span.attributes["operation.name"]): span for span in spans if span.attributes}


def _post(harness: Harness, body: str = VALID_BODY, headers: dict[str, str] | None = None) -> Any:
    return harness.client.post(
        "/api/instance/v1/add",
        content=body,
        headers={"Authorization": f"Bearer {SECRET_TOKEN}", **(headers or {})},
    )


def test_disabled_flag_builds_no_tracing_and_no_exporter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("calculator_aws.config.tracing.OTLPSpanExporter", pytest.fail, raising=True)

    assert setup_tracing({**PROD_ENV, "OTEL_SDK_DISABLED": "true"}) is None
    assert setup_tracing({"ENVIRONMENT": "dev"}) is None
    assert setup_tracing({"ENVIRONMENT": "local", "OTEL_SDK_DISABLED": "false"}) is None


def test_api_serves_the_plain_application_when_tracing_is_disabled(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    served: list[Any] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: served.append(app))

    assert api.main({**env, "OTEL_SDK_DISABLED": "true"}) == 0

    assert isinstance(served[0], FastAPI)


def test_api_serves_the_traced_application_in_prod(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    served: list[Any] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: served.append(app))
    prod = {**env, "ENVIRONMENT": "prod", "ALLOWED_ORIGIN": "https://app.example.org"}

    assert api.main(prod) == 0

    assert not isinstance(served[0], FastAPI)


def test_api_exits_non_zero_on_invalid_tracing_ratio(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("uvicorn.run", pytest.fail)
    invalid = {**env, "ENVIRONMENT": "prod", "OTEL_TRACES_SAMPLER_ARG": "1.5"}

    assert api.main(invalid) == 1
    assert "OTEL_TRACES_SAMPLER_ARG" in caplog.text


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OTEL_TRACES_SAMPLER_ARG", "abc"),
        ("OTEL_TRACES_SAMPLER_ARG", "nan"),
        ("OTEL_SDK_DISABLED", "1"),
    ],
)
def test_invalid_tracing_variables_name_the_variable(name: str, value: str) -> None:
    with pytest.raises(ConfigurationError, match=name) as raised:
        setup_tracing({**PROD_ENV, name: value})

    assert value not in str(raised.value)


def test_default_ratio_is_five_percent() -> None:
    assert TracingSettings().sampling_ratio == 0.05
    assert setup_tracing(PROD_ENV) is not None


def test_a_calculation_and_a_history_read_produce_the_four_span_kinds(harness: Harness) -> None:
    assert _post(harness).status_code == 200
    assert harness.client.get("/api/instance/v1/history", headers=_auth()).status_code == 200

    spans = harness.spans()

    operations = {str(span.attributes["operation.name"]) for span in spans if span.attributes}
    assert operations == {OP_REQUEST, OP_TOKEN_CHECK, OP_PUT_EVENTS, OP_HISTORY_READ}
    request = next(s for s in spans if s.name == "POST /api/instance/v1/add")
    token = _by_operation(spans)[OP_TOKEN_CHECK]
    assert token.parent is not None and token.parent.span_id in {
        s.context.span_id for s in spans if s.name.startswith(("POST", "GET"))
    }
    assert request.attributes is not None
    assert request.attributes["http.response.status_code"] == 200
    assert request.attributes["http.route"] == "/api/instance/v1/add"
    assert isinstance(request.attributes["correlation.id"], str)


def test_the_event_carries_no_trace_context(harness: Harness) -> None:
    _post(harness)

    (event,) = harness.publisher.events
    assert not [key for key in event.to_detail() if "trace" in key.lower()]
    assert "trace" not in repr(event.to_detail()).lower()


def test_the_load_balancer_trace_id_is_continued(harness: Harness) -> None:
    _post(harness, headers={"X-Amzn-Trace-Id": ALB_HEADER})

    spans = harness.spans()

    assert {format(span.context.trace_id, "032x") for span in spans} == {TRACE_ID}


def test_a_full_trace_header_is_continued_with_its_parent(harness: Harness) -> None:
    header = f"{ALB_HEADER};Parent=53995c3f42cd8ad8;Sampled=1"
    _post(harness, headers={"X-Amzn-Trace-Id": header})

    request = next(s for s in harness.spans() if s.name.startswith("POST"))

    assert format(request.context.trace_id, "032x") == TRACE_ID
    assert request.parent is not None and format(request.parent.span_id, "016x") == (
        "53995c3f42cd8ad8"
    )


@pytest.mark.parametrize("header", ["garbage", "Root=1-short", "Root=" + "x" * 600, ";;==;"])
def test_a_malformed_trace_header_starts_a_new_trace_and_still_answers(
    harness: Harness, header: str
) -> None:
    assert _post(harness, headers={"X-Amzn-Trace-Id": header}).status_code == 200

    request = next(s for s in harness.spans() if s.name.startswith("POST"))

    assert format(request.context.trace_id, "032x") != TRACE_ID
    assert request.parent is None


def test_span_attributes_come_from_the_allow_list_and_hold_no_request_data(
    harness: Harness,
) -> None:
    _post(harness, body=BODY, headers={"Cookie": "session=cookie-marker"})
    harness.client.get(f"/api/instance/v1/history?cursor={QUERY_VALUE}", headers=_auth())

    spans = harness.spans()

    assert spans
    for span in spans:
        assert set(span.attributes or {}) <= ALLOWED_ATTRIBUTES
        assert not span.events
        rendered = repr(dict(span.attributes or {})) + span.name
        for marker in (SECRET_TOKEN, "secret-operand-marker", QUERY_VALUE, "cookie-marker"):
            assert marker not in rendered


def test_an_unknown_route_is_named_by_a_fixed_template_not_the_raw_path(harness: Harness) -> None:
    assert harness.client.get("/api/instance/v1/secret-path-marker").status_code == 404

    (span,) = harness.spans()

    assert span.name == "GET unmatched"
    assert "secret-path-marker" not in repr(dict(span.attributes or {}))


def test_a_rejected_token_marks_the_spans_as_errors_without_the_reason() -> None:
    harness = Harness(InMemorySpanExporter(), verifier=RejectingVerifier())

    assert _post(harness).status_code == 401

    spans = harness.spans()
    token = _by_operation(spans)[OP_TOKEN_CHECK]
    assert not token.status.is_ok and token.status.description is None
    assert not token.events


def test_a_failing_exporter_still_answers_200() -> None:
    harness = Harness(FailingExporter())

    assert _post(harness).status_code == 200
    harness.tracing.flush()
    assert _post(harness).status_code == 200


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {SECRET_TOKEN}"}
