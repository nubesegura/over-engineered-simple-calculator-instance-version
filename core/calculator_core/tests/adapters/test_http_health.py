"""Task 4.2: the health endpoint (Requirements 6.1 to 6.4, Assumptions A2 and A13)."""

from calculator_core.application.ports.outbound import MAX_SIGN_OF_LIFE_AGE_SECONDS
from tests.adapters.conftest import HarnessFactory
from tests.fakes import FailingPublisher, FailingRepository, StubLiveness

HEALTH = "/api/instance/v1/health"


def test_health_answers_200_with_the_exact_body_and_no_token(make_harness: HarnessFactory) -> None:
    response = make_harness().client.get(HEALTH)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["content-type"] == "application/json"


def test_health_answers_200_with_a_recent_sign_of_life(make_harness: HarnessFactory) -> None:
    harness = make_harness(liveness=StubLiveness(MAX_SIGN_OF_LIFE_AGE_SECONDS))

    assert harness.client.get(HEALTH).status_code == 200


def test_health_answers_503_with_a_stale_sign_of_life(make_harness: HarnessFactory) -> None:
    harness = make_harness(liveness=StubLiveness(MAX_SIGN_OF_LIFE_AGE_SECONDS + 0.1))

    response = harness.client.get(HEALTH)

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_health_stays_200_while_the_repository_and_publisher_fail(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness(publisher=FailingPublisher(), repository=FailingRepository())

    assert harness.client.get(HEALTH).status_code == 200


def test_health_is_not_offered_on_the_neutral_prefix(make_harness: HarnessFactory) -> None:
    response = make_harness().client.get("/api/v1/health")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
    assert set(response.json()["error"]) == {"code", "message", "request_id"}


def test_health_carries_the_cors_header(make_harness: HarnessFactory) -> None:
    response = make_harness().client.get(HEALTH)

    assert "access-control-allow-origin" in response.headers
