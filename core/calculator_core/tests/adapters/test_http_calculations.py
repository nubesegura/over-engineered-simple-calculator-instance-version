"""Task 3.1: calculation routes, body handling, errors, CORS and notification (Req 1, 3.2, 5)."""

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import Response

from tests.adapters.conftest import AUTH, ORIGIN, PREFIXES, Harness, HarnessFactory
from tests.fakes import CrashingPublisher, FailingNotifier, FailingPublisher

ERROR_KEYS = {"code", "message", "request_id"}


def _post(harness: Harness, path: str, content: bytes | str | None, **kwargs: Any) -> Response:
    response: Response = harness.client.post(path, content=content, headers=AUTH, **kwargs)
    return response


def _assert_error(
    response: Response, status: int, code: str, message: str | None = None
) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    assert response.headers["access-control-allow-origin"] == ORIGIN
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == ERROR_KEYS
    assert body["error"]["code"] == code
    if message is not None:
        assert body["error"]["message"] == message
    uuid.UUID(body["error"]["request_id"])
    error: dict[str, Any] = body["error"]
    return error


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize(
    ("operation", "expected"), [("add", "7"), ("sub", "3"), ("mul", "10"), ("div", "2.5")]
)
def test_calculation_succeeds_on_both_prefixes(
    harness: Harness, prefix: str, operation: str, expected: str
) -> None:
    response = _post(harness, f"{prefix}/{operation}", json.dumps({"a": 5, "b": 2}))

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ORIGIN
    body = response.json()
    assert set(body) == {"calculation_id", "operation", "a", "b", "result", "backend"}
    uuid.UUID(body["calculation_id"])
    assert (body["operation"], body["a"], body["b"], body["result"]) == (
        operation,
        "5",
        "2",
        expected,
    )
    assert body["backend"] == "instance"


def test_decimals_are_exact_and_fixed_point(harness: Harness) -> None:
    added = _post(harness, "/api/v1/add", '{"a": 0.1, "b": 0.2}').json()
    divided = _post(harness, "/api/v1/div", '{"a": "10", "b": " 0.5 "}').json()

    assert (added["result"], added["a"], added["b"]) == ("0.3", "0.1", "0.2")
    assert (divided["result"], divided["b"]) == ("20", "0.5")


def test_backend_name_comes_from_settings(make_harness: HarnessFactory) -> None:
    harness = make_harness(backend_name="other")

    assert _post(harness, "/api/v1/add", '{"a": 1, "b": 1}').json()["backend"] == "other"


def test_success_publishes_one_event_with_the_request_id_as_correlation_id(
    harness: Harness,
) -> None:
    response = _post(harness, "/api/v1/mul", '{"a": 2, "b": 3}')

    (event,) = harness.publisher.events
    assert str(event.calculation_id) == response.json()["calculation_id"]
    assert event.operation == "mul"
    uuid.UUID(event.correlation_id)
    assert harness.notifier.reports == []


def test_every_request_gets_its_own_request_id(harness: Harness) -> None:
    ids = {
        _post(harness, "/api/v1/div", '{"a": 1, "b": 0}').json()["error"]["request_id"]
        for _ in range(3)
    }

    assert len(ids) == 3


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize(
    ("content", "code", "message"),
    [
        (None, "VALIDATION_ERROR", "Request body is required."),
        ("", "VALIDATION_ERROR", "Request body is required."),
        ("not json", "VALIDATION_ERROR", "Request body must be valid JSON."),
        (b"\xff\xfe{}", "VALIDATION_ERROR", "Request body must be valid JSON."),
        ("[1, 2]", "VALIDATION_ERROR", "Request body must be a JSON object."),
        ('"text"', "VALIDATION_ERROR", "Request body must be a JSON object."),
        ("null", "VALIDATION_ERROR", "Request body must be a JSON object."),
        ('{"b": 1}', "VALIDATION_ERROR", "Field 'a' is required."),
        ('{"a": 1}', "VALIDATION_ERROR", "Field 'b' is required."),
        ('{"a": true, "b": 1}', "INVALID_OPERAND", "Field 'a' must be a number."),
        ('{"a": 1, "b": null}', "INVALID_OPERAND", "Field 'b' must be a number."),
        ('{"a": [1], "b": 1}', "INVALID_OPERAND", "Field 'a' must be a number."),
        ('{"a": {"x": 1}, "b": 1}', "INVALID_OPERAND", "Field 'a' must be a number."),
        ('{"a": "abc", "b": 1}', "INVALID_OPERAND", "Field 'a' must be a number."),
        ('{"a": NaN, "b": 1}', "INVALID_OPERAND", "Operands must be finite numbers."),
        ('{"a": "Infinity", "b": 1}', "INVALID_OPERAND", "Operands must be finite numbers."),
        ('{"a": 1e16, "b": 1}', "INVALID_OPERAND", None),
        ('{"a": 1, "b": 1e-16}', "INVALID_OPERAND", None),
        ('{"a": 1.0000000000000000, "b": 1}', "INVALID_OPERAND", None),
        ('{"a": 1e99999999, "b": 1}', "INVALID_OPERAND", None),
    ],
)
def test_bad_requests_answer_400_with_no_event_and_no_notification(
    harness: Harness, prefix: str, content: str | bytes | None, code: str, message: str | None
) -> None:
    response = _post(harness, f"{prefix}/add", content)

    _assert_error(response, 400, code, message)
    assert harness.publisher.events == []
    assert harness.notifier.reports == []


@pytest.mark.parametrize("zero", ["0", "-0", "0.000"])
def test_division_by_zero_is_a_400(harness: Harness, zero: str) -> None:
    response = _post(harness, "/api/instance/v1/div", '{"a": 5, "b": ' + zero + "}")

    _assert_error(response, 400, "DIVISION_BY_ZERO", "Division by zero is not allowed.")
    assert harness.publisher.events == []
    assert harness.notifier.reports == []


@pytest.mark.parametrize(
    "content",
    [
        "[" * 20000,
        '{"a": ' + "[" * 5000 + "}",
        '{"a": 1e99999999999999999999999, "b": 1}',
        '{"a": ' + "9" * 5000 + ', "b": 1}',
        '{"a": 1, "b": 1, "a": 2}',
    ],
)
def test_hostile_bodies_never_become_a_500(harness: Harness, content: str) -> None:
    response = _post(harness, "/api/v1/add", content)

    assert response.status_code in (200, 400)
    assert harness.notifier.reports == []


def test_body_over_16_kb_is_rejected(harness: Harness) -> None:
    body = '{"a": 1, "b": 1}' + " " * (16 * 1024)

    response = _post(harness, "/api/v1/add", body)

    _assert_error(response, 400, "VALIDATION_ERROR", "Request body is too large.")
    assert harness.publisher.events == []


def test_streamed_body_over_16_kb_is_rejected_without_a_declared_length(
    harness: Harness,
) -> None:
    def chunks() -> Iterator[bytes]:
        yield b'{"a": 1, "b": 1}'
        for _ in range(40):
            yield b" " * 1024

    response = harness.client.post("/api/v1/add", content=chunks(), headers=AUTH)

    _assert_error(response, 400, "VALIDATION_ERROR", "Request body is too large.")


def test_body_of_exactly_16_kb_is_accepted(harness: Harness) -> None:
    body = '{"a": 1, "b": 1}'
    body += " " * (16 * 1024 - len(body))

    assert _post(harness, "/api/v1/add", body).status_code == 200


def test_infrastructure_failure_is_a_generic_500_with_one_notification(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness(publisher=FailingPublisher())

    response = _post(harness, "/api/v1/add", '{"a": 1, "b": 2}')

    error = _assert_error(response, 500, "INTERNAL_ERROR", "An internal error occurred.")
    (report,) = harness.notifier.reports
    assert report.error_type == "InfrastructureError"
    assert report.error_message == "InfrastructureError: An internal error occurred."
    assert report.correlation_id == error["request_id"]
    assert report.environment == "dev"
    assert report.service == "calculator-api"
    assert "Traceback" not in response.text
    assert "bus is down" not in response.text


def test_unexpected_exception_is_a_generic_500_and_its_text_never_leaks(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness(publisher=CrashingPublisher())

    response = _post(harness, "/api/v1/add", '{"a": 1, "b": 2}')

    _assert_error(response, 500, "INTERNAL_ERROR", "An internal error occurred.")
    (report,) = harness.notifier.reports
    assert report.error_type == "RuntimeError"
    assert "secret" not in repr(report)
    assert "secret" not in response.text


def test_a_failing_notifier_is_logged_and_the_answer_is_still_500(
    make_harness: HarnessFactory, caplog: pytest.LogCaptureFixture
) -> None:
    notifier = FailingNotifier()
    harness = make_harness(publisher=FailingPublisher(), notifier=notifier)

    with caplog.at_level("ERROR"):
        response = _post(harness, "/api/v1/add", '{"a": 1, "b": 2}')

    _assert_error(response, 500, "INTERNAL_ERROR", "An internal error occurred.")
    assert notifier.calls == 1
    assert "ERROR_NOTIFIER_FAILED" in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.parametrize("prefix", PREFIXES)
def test_unknown_paths_are_404_with_the_standard_body(harness: Harness, prefix: str) -> None:
    for path in (f"{prefix}/pow", f"{prefix}/add/", "/", "/api", "/docs", "/openapi.json"):
        response = harness.client.post(path, headers=AUTH, content="{}")

        _assert_error(response, 404, "NOT_FOUND")
    assert harness.notifier.reports == []


@pytest.mark.parametrize("prefix", PREFIXES)
def test_known_paths_with_another_method_are_405(harness: Harness, prefix: str) -> None:
    for response in (
        harness.client.get(f"{prefix}/add", headers=AUTH),
        harness.client.put(f"{prefix}/div", headers=AUTH, content="{}"),
        harness.client.delete(f"{prefix}/history", headers=AUTH),
        harness.client.post(f"{prefix}/history", headers=AUTH, content="{}"),
    ):
        _assert_error(response, 405, "METHOD_NOT_ALLOWED")
    assert harness.notifier.reports == []


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("operation", ["add", "sub", "mul", "div", "history"])
def test_preflight_answers_200_without_a_token(
    harness: Harness, prefix: str, operation: str
) -> None:
    response = harness.client.options(f"{prefix}/{operation}")

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert response.headers["access-control-allow-methods"] == "GET,POST,OPTIONS"
    assert response.headers["access-control-allow-headers"] == "Content-Type,Authorization"
    assert harness.verifier.tokens == []


def test_preflight_of_an_unknown_path_is_a_404(harness: Harness) -> None:
    _assert_error(harness.client.options("/api/v1/pow"), 404, "NOT_FOUND")
