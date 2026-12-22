"""Task 3.3: structured logs and the no-leak assertions (Requirements 4.4, 5.5, 9.2, 9.3)."""

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from calculator_core.config.logging import configure_logging
from tests.adapters.conftest import TOKEN, Harness, HarnessFactory
from tests.fakes import FailingPublisher, FakeTokenVerifier, valid_claims

PROBE_HEADERS = {"X-Probe-Header": "probe-header-value", "User-Agent": "probe-agent"}
AUTH_HEADERS = {"Authorization": f"Bearer {TOKEN}", **PROBE_HEADERS}


class LogCapture:
    def __init__(self, stream: io.StringIO) -> None:
        self._stream = stream

    def lines(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self._stream.getvalue().splitlines() if line]

    def raw(self) -> str:
        return self._stream.getvalue()

    def messages(self) -> list[str]:
        return [line["message"] for line in self.lines()]


@pytest.fixture
def logs() -> Iterator[LogCapture]:
    stream = io.StringIO()
    handler = configure_logging("INFO", stream)
    yield LogCapture(stream)
    _restore(handler)


def _restore(handler: logging.Handler) -> None:
    logging.getLogger().removeHandler(handler)
    logging.getLogger("calculator_core").setLevel(logging.NOTSET)


def _assert_no_leak(capture: LogCapture, *extra: str) -> None:
    raw = capture.raw().lower()
    forbidden = [
        "authorization",
        "bearer",
        TOKEN,
        "x-probe-header",
        "probe-header-value",
        "probe-agent",
        "user-agent",
        valid_claims()["sub"],
        "token_use",
        *extra,
    ]
    for text in forbidden:
        assert text.lower() not in raw, text


def test_a_successful_request_logs_received_and_sent_with_the_request_id(
    harness: Harness, logs: LogCapture
) -> None:
    response = harness.client.post("/api/v1/add", content='{"a": 1, "b": 2}', headers=AUTH_HEADERS)

    assert response.status_code == 200
    lines = logs.lines()
    assert [line["message"] for line in lines] == ["Request received", "Response sent"]
    request_id = lines[0]["request_id"]
    assert all(line["request_id"] == request_id for line in lines)
    assert harness.publisher.events[0].correlation_id == request_id
    assert lines[0]["method"] == "POST"
    assert lines[0]["path"] == "/api/v1/add"
    assert lines[0]["body"] == '{"a": 1, "b": 2}'
    assert lines[1]["status"] == 200
    assert (lines[1]["method"], lines[1]["path"]) == ("POST", "/api/v1/add")
    assert {"timestamp", "level", "logger"} <= set(lines[0])
    _assert_no_leak(logs)


def test_a_history_request_logs_the_query(harness: Harness, logs: LogCapture) -> None:
    harness.client.get("/api/v1/history?limit=5", headers=AUTH_HEADERS)

    assert logs.lines()[0]["query"] == "limit=5"


def test_a_rejected_request_logs_a_warning_with_the_code_and_the_id(
    harness: Harness, logs: LogCapture
) -> None:
    response = harness.client.post("/api/v1/div", content='{"a": 1, "b": 0}', headers=AUTH_HEADERS)

    request_id = response.json()["error"]["request_id"]
    rejected = [line for line in logs.lines() if line["message"] == "Request rejected"]
    assert len(rejected) == 1
    assert (rejected[0]["level"], rejected[0]["code"]) == ("WARNING", "DIVISION_BY_ZERO")
    assert rejected[0]["request_id"] == request_id
    assert rejected[0]["reason"] == "Division by zero is not allowed."
    assert logs.messages()[-1] == "Response sent"
    _assert_no_leak(logs)


def test_an_unauthorized_request_logs_only_the_marker_and_the_response(
    make_harness: HarnessFactory, logs: LogCapture
) -> None:
    harness = make_harness(verifier=FakeTokenVerifier(claims=valid_claims(token_use="access")))

    response = harness.client.post("/api/v1/add", content='{"a": 1}', headers=AUTH_HEADERS)

    assert response.status_code == 401
    assert logs.messages() == ["Request unauthorized: UNAUTHORIZED", "Response sent"]
    assert logs.lines()[0]["request_id"] == response.json()["error"]["request_id"]
    assert "body" not in logs.lines()[0]
    _assert_no_leak(logs, '"a": 1')


def test_an_unexpected_failure_logs_the_error_without_any_message_text(
    make_harness: HarnessFactory, logs: LogCapture
) -> None:
    harness = make_harness(publisher=FailingPublisher())

    response = harness.client.post("/api/v1/add", content='{"a": 1, "b": 2}', headers=AUTH_HEADERS)

    assert response.status_code == 500
    failure = [
        line
        for line in logs.lines()
        if line["message"] == "Internal error while processing request"
    ]
    assert len(failure) == 1
    assert failure[0]["level"] == "ERROR"
    assert failure[0]["error_type"] == "InfrastructureError"
    assert failure[0]["request_id"] == response.json()["error"]["request_id"]
    assert isinstance(failure[0]["frames"], list)
    _assert_no_leak(logs, "bus is down")


def test_long_bodies_are_cut_at_2000_characters(harness: Harness, logs: LogCapture) -> None:
    body = '{"a": 1, "b": 2}' + " " * 3000

    harness.client.post("/api/v1/add", content=body, headers=AUTH_HEADERS)

    logged = logs.lines()[0]["body"]
    assert logged.startswith('{"a": 1, "b": 2}')
    assert len(logged) == 2000 + len("...(truncated)")
    assert logged.endswith("...(truncated)")


def test_control_characters_in_the_body_are_escaped(harness: Harness, logs: LogCapture) -> None:
    body = 'x\r\nFAKE {"message": "forged"}\x00\x1b[31m'

    harness.client.post("/api/v1/add", content=body, headers=AUTH_HEADERS)

    logged = logs.lines()[0]["body"]
    assert len(logs.raw().splitlines()) == len(logs.lines())
    assert logs.messages()[0] == "Request received"
    assert "\\r\\n" in logged
    assert "\\x00" in logged
    assert "\r" not in logged
    assert "\x1b" not in logged


@pytest.mark.parametrize(
    ("leak", "secret"),
    [
        ("password=hunter2", "hunter2"),
        ("token: abc.def.ghi", "abc.def.ghi"),
        ("secret = s3cr3t", "s3cr3t"),
        ("Authorization: Bearer abcdef", "abcdef"),
        ("eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl", "eyJzdWIiOiIxIn0"),
        ("AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
    ],
)
def test_secret_looking_text_in_a_body_is_redacted(
    harness: Harness, logs: LogCapture, leak: str, secret: str
) -> None:
    harness.client.post("/api/v1/add", content=f'{{"a": "{leak}"}}', headers=AUTH_HEADERS)

    assert secret not in logs.raw()
    assert "[REDACTED]" in logs.raw()


def test_every_line_is_valid_json_with_the_id_for_all_outcomes(
    make_harness: HarnessFactory, logs: LogCapture
) -> None:
    harness = make_harness()
    harness.client.post("/api/v1/add", content='{"a": 1, "b": 2}', headers=AUTH_HEADERS)
    harness.client.post("/api/v1/add", content="oops", headers=AUTH_HEADERS)
    harness.client.post("/api/v1/add", content="{}")
    harness.client.get("/api/v1/nothing", headers=AUTH_HEADERS)

    lines = logs.lines()
    assert len(lines) >= 8
    assert all(line["request_id"] for line in lines)


def test_the_response_line_of_a_404_names_only_the_method_and_a_bounded_path(
    harness: Harness, logs: LogCapture
) -> None:
    path = "/x%0d%0aFAKE/password=hunter2,/" + "a" * 3000

    harness.client.get(f"{path}?probe=query-value", headers={**AUTH_HEADERS, "Host": "evil/h?x"})

    (sent,) = logs.lines()
    assert len(logs.raw().splitlines()) == 1
    assert (sent["message"], sent["method"], sent["status"]) == ("Response sent", "GET", 404)
    assert sent["path"].startswith("/x\r\nFAKE/password=[REDACTED]")
    assert len(sent["path"]) == 200
    assert "query" not in sent
    _assert_no_leak(logs, "query-value", "hunter2", "evil")


def test_a_logged_exception_keeps_types_and_frames_on_one_line_without_message_text(
    logs: LogCapture,
) -> None:
    try:
        try:
            raise KeyError("operand-12345")
        except KeyError as error:
            raise ExceptionGroup("password=hunter2", [ValueError("claim-value")]) from error
    except ExceptionGroup:
        logging.getLogger("uvicorn.error").exception("Exception in ASGI application")

    (line,) = logs.lines()
    assert len(logs.raw().splitlines()) == 1
    assert [item["type"] for item in line["exception"]] == [
        "ExceptionGroup",
        "KeyError",
        "ValueError",
    ]
    assert line["exception"][0]["frames"][0].startswith("test_http_logging.py:")
    for text in ("operand-12345", "hunter2", "claim-value"):
        assert text not in logs.raw()


def test_a_token_crossing_the_path_limit_is_redacted_before_the_cut(
    harness: Harness, logs: LogCapture
) -> None:
    harness.client.get("/" + "a" * 190 + "/eyJhbGciOi.eyJzdWIiOi." + "s" * 100)

    assert "eyJ" not in logs.raw()


@pytest.mark.parametrize("token", ["eyJhbGciOi.eyJzdWIiOi", "eyJhbGciOi.eyJzdWIiOi.c2ln"])
def test_a_token_is_redacted_with_or_without_its_second_dot(logs: LogCapture, token: str) -> None:
    text = "keyJson.load of eyJ in file.name, version 1.2.3"

    logging.getLogger("calculator_core").info("%s %s", text, token)

    assert logs.messages() == [f"{text} [REDACTED]"]


def test_a_method_or_path_that_is_not_text_is_written_as_is(logs: LogCapture) -> None:
    logging.getLogger("calculator_core").info("odd", extra={"method": 5, "path": None})

    assert (logs.lines()[0]["method"], logs.lines()[0]["path"]) == (5, None)


@pytest.mark.parametrize(
    ("suppress", "types"), [(False, ["ValueError", "KeyError"]), (True, ["ValueError"])]
)
def test_the_implicit_context_is_followed_unless_suppressed(
    logs: LogCapture, suppress: bool, types: list[str]
) -> None:
    try:
        try:
            raise KeyError("first")
        except KeyError:
            if suppress:
                raise ValueError("second") from None
            raise ValueError("second")  # noqa: B904 - the implicit context is under test
    except ValueError:
        logging.getLogger("calculator_core").exception("failed")

    assert [item["type"] for item in logs.lines()[0]["exception"]] == types


def test_a_cut_exception_chain_says_so(logs: LogCapture) -> None:
    error: Exception = KeyError("root")
    for _ in range(12):
        wrapper = ValueError("wrapper")
        wrapper.__cause__ = error
        error = wrapper

    logging.getLogger("calculator_core").error("failed", exc_info=error)

    described = logs.lines()[0]["exception"]
    assert len(described) == 11
    assert described[-1] == {"type": "...truncated", "frames": []}


def test_logging_an_exception_outside_an_except_block_adds_no_field(logs: LogCapture) -> None:
    logging.getLogger("calculator_core").error("No active exception", exc_info=True)

    assert "exception" not in logs.lines()[0]


def test_log_level_applies_to_application_loggers_only() -> None:
    stream = io.StringIO()
    handler = configure_logging("ERROR", stream)

    logging.getLogger("calculator_core.http").warning("hidden")
    logging.getLogger("botocore").info("hidden too")
    logging.getLogger("botocore").warning("third party warning")
    logging.getLogger("urllib3").debug("hidden three")

    assert "hidden" not in stream.getvalue()
    assert "third party warning" in stream.getvalue()
    assert logging.getLogger("botocore").level == logging.WARNING
    assert logging.getLogger("boto3").level == logging.WARNING
    assert logging.getLogger("urllib3").level == logging.WARNING
    _restore(handler)


def test_configuring_twice_keeps_a_single_json_handler() -> None:
    first = configure_logging("INFO", io.StringIO())
    second = configure_logging("INFO", io.StringIO())

    handlers = [h for h in logging.getLogger().handlers if h in (first, second)]
    assert handlers == [second]
    _restore(second)
