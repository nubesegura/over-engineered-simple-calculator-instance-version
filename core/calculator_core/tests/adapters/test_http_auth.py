"""Task 3.2: bearer token, claims check and 401 (Requirement 4)."""

from typing import Any

import pytest

from calculator_core.domain.errors import AuthenticationError
from tests.adapters.conftest import AUTH, ORIGIN, PREFIXES, TOKEN, Harness, HarnessFactory
from tests.fakes import APP_CLIENT_ID, FakeTokenVerifier, valid_claims

BODY = '{"a": 1, "b": 2}'


def _call(harness: Harness, prefix: str, kind: str, headers: dict[str, str]) -> Any:
    if kind == "post":
        return harness.client.post(f"{prefix}/add", content=BODY, headers=headers)
    return harness.client.get(f"{prefix}/history", headers=headers)


def _assert_401(response: Any) -> None:
    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == ORIGIN
    error = response.json()["error"]
    assert (error["code"], error["message"]) == ("UNAUTHORIZED", "Unauthorized.")
    assert error["request_id"]


def _assert_nothing_ran(harness: Harness) -> None:
    assert harness.publisher.events == []
    assert harness.notifier.reports == []


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("kind", ["post", "get"])
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer "},
        {"Authorization": "Basic abc"},
        {"Authorization": f"Token {TOKEN}"},
        {"Authorization": f"Bearer {TOKEN} extra"},
        {"Authorization": TOKEN},
        {"Authorization": "Bearer " + "x" * 20000},
    ],
    ids=lambda headers: str(headers)[:40],
)
def test_missing_or_malformed_header_is_a_401_before_any_use_case(
    harness: Harness, prefix: str, kind: str, headers: dict[str, str]
) -> None:
    _assert_401(_call(harness, prefix, kind, headers))

    _assert_nothing_ran(harness)
    assert harness.verifier.tokens == []


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("kind", ["post", "get"])
def test_verifier_rejection_is_a_401(make_harness: HarnessFactory, prefix: str, kind: str) -> None:
    harness = make_harness(verifier=FakeTokenVerifier(error=AuthenticationError("any")))

    _assert_401(_call(harness, prefix, kind, AUTH))

    _assert_nothing_ran(harness)
    assert harness.verifier.tokens == [TOKEN]


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("kind", ["post", "get"])
@pytest.mark.parametrize(
    "claims",
    [
        valid_claims(token_use="access"),
        {"aud": APP_CLIENT_ID},
        valid_claims(aud="another-client"),
        {"token_use": "id"},
        {},
        valid_claims(aud=["test-app-client-id"]),  # type: ignore[arg-type]
    ],
)
def test_wrong_claims_are_a_401(
    make_harness: HarnessFactory, prefix: str, kind: str, claims: dict[str, Any]
) -> None:
    harness = make_harness(verifier=FakeTokenVerifier(claims=claims))

    _assert_401(_call(harness, prefix, kind, AUTH))

    _assert_nothing_ran(harness)


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("kind", ["post", "get"])
def test_valid_token_and_claims_pass(harness: Harness, prefix: str, kind: str) -> None:
    assert _call(harness, prefix, kind, AUTH).status_code == 200
    assert harness.verifier.tokens == [TOKEN]


def test_scheme_is_case_insensitive(harness: Harness) -> None:
    response = harness.client.get("/api/v1/history", headers={"Authorization": f"bearer {TOKEN}"})

    assert response.status_code == 200


def test_an_unexpected_verifier_bug_is_a_500_and_never_lets_the_request_through(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness(verifier=FakeTokenVerifier(error=RuntimeError("keys broke")))

    response = _call(harness, "/api/v1", "post", AUTH)

    assert response.status_code == 500
    assert harness.publisher.events == []
    assert len(harness.notifier.reports) == 1


@pytest.mark.parametrize("prefix", PREFIXES)
def test_preflight_needs_no_token(harness: Harness, prefix: str) -> None:
    assert harness.client.options(f"{prefix}/add").status_code == 200
    assert harness.verifier.tokens == []


def test_local_run_without_a_token_skips_the_check(make_harness: HarnessFactory) -> None:
    harness = make_harness(environment="local")

    response = harness.client.post("/api/v1/add", content=BODY)

    assert response.status_code == 200
    assert harness.verifier.tokens == []


@pytest.mark.parametrize(
    "claims", [valid_claims(token_use="access"), valid_claims(aud="another-client")]
)
def test_local_run_still_checks_a_token_that_is_present(
    make_harness: HarnessFactory, claims: dict[str, str]
) -> None:
    harness = make_harness(environment="local", verifier=FakeTokenVerifier(claims=claims))

    _assert_401(harness.client.post("/api/v1/add", content=BODY, headers=AUTH))


def test_local_run_with_a_malformed_header_is_a_401(make_harness: HarnessFactory) -> None:
    harness = make_harness(environment="local")

    _assert_401(harness.client.post("/api/v1/add", content=BODY, headers={"Authorization": "x"}))
