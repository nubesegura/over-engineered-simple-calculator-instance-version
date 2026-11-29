"""Task 4.3: contract tests (constitution section 6, Requirements 1, 2, 4 and 5).

Both path prefixes must answer identically (ignoring generated ids), and the error
bodies must carry the reference status codes, codes and messages.
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from httpx import Response

from calculator_core.domain.calculation import Calculation
from calculator_core.domain.operation import Operation
from tests.adapters.conftest import AUTH, ORIGIN, Harness, HarnessFactory
from tests.fakes import (
    APP_CLIENT_ID,
    CrashingPublisher,
    FailingPublisher,
    FakeTokenVerifier,
    StubLiveness,
    valid_claims,
)

NEUTRAL = "/api/v1"
INSTANCE = "/api/instance/v1"
UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HEADERS_OF_INTEREST = (
    "content-type",
    "access-control-allow-origin",
    "access-control-allow-methods",
    "access-control-allow-headers",
)
BASE = datetime(2026, 1, 1, 10, tzinfo=UTC)


@dataclass
class Case:
    method: str
    suffix: str
    headers: dict[str, str] | None = field(default_factory=lambda: dict(AUTH))
    content: str | None = None
    params: dict[str, str] | None = None
    seed: int = 0


def _seed(harness: Harness, count: int) -> None:
    for index in range(count):
        harness.repository.save(
            Calculation(
                id=UUID(int=index + 1),
                operation=Operation.MUL,
                operand_a=Decimal("1.5"),
                operand_b=Decimal("2"),
                result=Decimal("3.0"),
                occurred_at=BASE + timedelta(minutes=index),
                correlation_id="corr",
            )
        )


def _send(harness: Harness, prefix: str, case: Case) -> Response:
    response: Response = harness.client.request(
        case.method,
        f"{prefix}{case.suffix}",
        headers=case.headers,
        content=case.content,
        params=case.params,
    )
    return response


def _normalise(response: Response) -> dict[str, Any]:
    """Status, headers of interest and body, with generated ids replaced by a marker."""
    return {
        "status": response.status_code,
        "headers": {name: response.headers.get(name) for name in HEADERS_OF_INTEREST},
        "body": UUID_PATTERN.sub("<uuid>", response.text.replace(" ", "")),
    }


def _fresh(make_harness: HarnessFactory, **kwargs: Any) -> Harness:
    return make_harness(**kwargs)


CASES = {
    "add ok": Case("POST", "/add", content='{"a": 0.1, "b": "0.2"}'),
    "sub ok": Case("POST", "/sub", content='{"a": 5, "b": 2}'),
    "mul ok": Case("POST", "/mul", content='{"a": " 1.5 ", "b": 2}'),
    "div ok": Case("POST", "/div", content='{"a": 10, "b": 0.5}'),
    "div by zero": Case("POST", "/div", content='{"a": 1, "b": -0}'),
    "overflow": Case("POST", "/mul", content='{"a": 1e15, "b": 1e15}'),
    "limit exceeded": Case("POST", "/add", content='{"a": 1e99999999, "b": 1}'),
    "not a number": Case("POST", "/add", content='{"a": true, "b": 1}'),
    "missing body": Case("POST", "/add", content=None),
    "invalid json": Case("POST", "/add", content="{nope"),
    "not an object": Case("POST", "/add", content="[1]"),
    "missing field": Case("POST", "/add", content='{"a": 1}'),
    "history empty": Case("GET", "/history"),
    "history page": Case("GET", "/history", params={"limit": "2"}, seed=5),
    "history default": Case("GET", "/history", seed=3),
    "history bad limit": Case("GET", "/history", params={"limit": "x"}),
    "history zero limit": Case("GET", "/history", params={"limit": "0"}),
    "history bad cursor": Case("GET", "/history", params={"cursor": "%%%"}),
    "no token": Case("POST", "/add", headers=None, content='{"a": 1, "b": 2}'),
    "no token history": Case("GET", "/history", headers=None),
    "malformed auth": Case("GET", "/history", headers={"Authorization": "Basic abc"}),
    "unknown path": Case("POST", "/pow", content="{}"),
    "wrong method": Case("GET", "/add"),
    "wrong method history": Case("DELETE", "/history"),
    "preflight add": Case("OPTIONS", "/add", headers=None),
    "preflight history": Case("OPTIONS", "/history", headers=None),
}


@pytest.mark.parametrize("name", list(CASES))
def test_both_prefixes_answer_identically(make_harness: HarnessFactory, name: str) -> None:
    case = CASES[name]
    answers = []
    for prefix in (INSTANCE, NEUTRAL):
        harness = _fresh(make_harness)
        _seed(harness, case.seed)
        answers.append(_normalise(_send(harness, prefix, case)))

    assert answers[0] == answers[1]
    assert answers[0]["headers"]["access-control-allow-origin"] == ORIGIN


@pytest.mark.parametrize(
    "failure", [FailingPublisher(), CrashingPublisher()], ids=["infrastructure", "unexpected"]
)
def test_both_prefixes_answer_a_server_failure_identically(
    make_harness: HarnessFactory, failure: Any
) -> None:
    case = Case("POST", "/add", content='{"a": 1, "b": 2}')
    answers = [
        _normalise(_send(_fresh(make_harness, publisher=failure), prefix, case))
        for prefix in (INSTANCE, NEUTRAL)
    ]

    assert answers[0] == answers[1]
    assert answers[0]["status"] == 500


@pytest.mark.parametrize(
    "claims",
    [valid_claims(token_use="access"), valid_claims(aud="another-client")],
    ids=["access-token", "wrong-audience"],
)
def test_both_prefixes_reject_bad_claims_identically(
    make_harness: HarnessFactory, claims: dict[str, str]
) -> None:
    case = Case("GET", "/history")
    answers = [
        _normalise(_send(_fresh(make_harness, verifier=FakeTokenVerifier(claims)), prefix, case))
        for prefix in (INSTANCE, NEUTRAL)
    ]

    assert answers[0] == answers[1]
    assert answers[0]["status"] == 401


# Reference values: status, code and message of the sls backend (Requirements 1, 2, 4, 5).
REFERENCE_ERRORS = [
    (Case("POST", "/add", content=None), 400, "VALIDATION_ERROR", "Request body is required."),
    (
        Case("POST", "/add", content="x"),
        400,
        "VALIDATION_ERROR",
        "Request body must be valid JSON.",
    ),
    (
        Case("POST", "/add", content="[]"),
        400,
        "VALIDATION_ERROR",
        "Request body must be a JSON object.",
    ),
    (Case("POST", "/add", content='{"b": 1}'), 400, "VALIDATION_ERROR", "Field 'a' is required."),
    (
        Case("POST", "/add", content='{"a": 1, "b": "x"}'),
        400,
        "INVALID_OPERAND",
        "Field 'b' must be a number.",
    ),
    (
        Case("POST", "/div", content='{"a": 1, "b": "0.000"}'),
        400,
        "DIVISION_BY_ZERO",
        "Division by zero is not allowed.",
    ),
    (
        Case("GET", "/history", params={"limit": "abc"}),
        400,
        "INVALID_QUERY",
        "limit must be an integer.",
    ),
    (
        Case("GET", "/history", params={"limit": "0"}),
        400,
        "INVALID_QUERY",
        "limit must be greater than 0.",
    ),
    (Case("GET", "/history", params={"cursor": "!!"}), 400, "INVALID_QUERY", "Invalid cursor."),
    (Case("GET", "/history", headers=None), 401, "UNAUTHORIZED", "Unauthorized."),
    (Case("POST", "/pow", content="{}"), 404, "NOT_FOUND", None),
    (Case("GET", "/add"), 405, "METHOD_NOT_ALLOWED", None),
]


@pytest.mark.parametrize("prefix", [INSTANCE, NEUTRAL])
@pytest.mark.parametrize(
    ("case", "status", "code", "message"),
    REFERENCE_ERRORS,
    ids=[f"{case.method}{case.suffix}-{code}" for case, _, code, _ in REFERENCE_ERRORS],
)
def test_error_bodies_match_the_reference(
    harness: Harness, prefix: str, case: Case, status: int, code: str, message: str | None
) -> None:
    response = _send(harness, prefix, case)

    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert list(body) == ["error"]
    assert set(body["error"]) == {"code", "message", "request_id"}
    assert body["error"]["code"] == code
    if message is not None:
        assert body["error"]["message"] == message
    assert UUID_PATTERN.fullmatch(body["error"]["request_id"])


@pytest.mark.parametrize("prefix", [INSTANCE, NEUTRAL])
def test_server_error_body_matches_the_reference(make_harness: HarnessFactory, prefix: str) -> None:
    harness = make_harness(publisher=FailingPublisher())

    response = _send(harness, prefix, Case("POST", "/add", content='{"a": 1, "b": 2}'))

    assert response.status_code == 500
    error = response.json()["error"]
    assert (error["code"], error["message"]) == ("INTERNAL_ERROR", "An internal error occurred.")
    assert set(error) == {"code", "message", "request_id"}


@pytest.mark.parametrize("prefix", [INSTANCE, NEUTRAL])
def test_calculation_body_has_exactly_the_six_fields(harness: Harness, prefix: str) -> None:
    response = _send(harness, prefix, Case("POST", "/div", content='{"a": 10, "b": 0.5}'))

    body = response.json()
    assert response.status_code == 200
    assert list(sorted(body)) == sorted(
        ["calculation_id", "operation", "a", "b", "result", "backend"]
    )
    assert (body["operation"], body["a"], body["b"], body["result"]) == ("div", "10", "0.5", "20")
    assert body["backend"] == "instance"
    assert UUID_PATTERN.fullmatch(body["calculation_id"])


@pytest.mark.parametrize("prefix", [INSTANCE, NEUTRAL])
def test_history_items_have_exactly_six_fields_and_no_backend(
    harness: Harness, prefix: str
) -> None:
    _seed(harness, 2)

    body = _send(harness, prefix, Case("GET", "/history")).json()

    assert set(body) == {"items", "next_cursor"}
    assert body["next_cursor"] is None
    assert len(body["items"]) == 2
    for item in body["items"]:
        assert set(item) == {"calculation_id", "operation", "a", "b", "result", "occurred_at"}
        assert "backend" not in item
    assert body["items"][0]["calculation_id"] == str(UUID(int=2))


def test_the_same_token_rules_apply_on_both_prefixes(make_harness: HarnessFactory) -> None:
    for prefix in (INSTANCE, NEUTRAL):
        verifier = FakeTokenVerifier()
        harness = make_harness(verifier=verifier)

        _send(harness, prefix, Case("GET", "/history"))

        assert verifier.tokens == [AUTH["Authorization"].removeprefix("Bearer ")]
        assert verifier.claims["aud"] == APP_CLIENT_ID


def test_health_is_offered_only_on_the_instance_prefix(make_harness: HarnessFactory) -> None:
    harness = make_harness(liveness=StubLiveness(0.0))

    ok = harness.client.get(f"{INSTANCE}/health")
    missing = harness.client.get(f"{NEUTRAL}/health")

    assert (ok.status_code, ok.json()) == (200, {"status": "ok"})
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"
