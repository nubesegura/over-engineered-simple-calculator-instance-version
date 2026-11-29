"""Fixtures for the HTTP adapter tests: real use cases over in-memory adapters."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from calculator_core.adapters.outbound.in_memory.notifier import LoggingErrorNotifier
from calculator_core.adapters.outbound.in_memory.publisher import InMemoryEventPublisher
from calculator_core.adapters.outbound.in_memory.repository import InMemoryCalculationRepository
from calculator_core.application.ports.outbound import (
    CalculationRepository,
    ErrorNotifier,
    EventPublisher,
    WorkerLiveness,
)
from calculator_core.config.container import Container, build_container
from calculator_core.config.http_app import create_http_app
from calculator_core.config.settings import Settings
from tests.fakes import APP_CLIENT_ID, FakeTokenVerifier, StubLiveness

ORIGIN = "https://front.example"
TOKEN = "header.payload.signature-value"  # noqa: S105 - a fake token text for no-leak assertions
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PREFIXES = ["/api/instance/v1", "/api/v1"]


@dataclass
class Harness:
    client: TestClient
    container: Container
    publisher: Any
    notifier: Any
    repository: Any
    verifier: FakeTokenVerifier
    extras: dict[str, Any] = field(default_factory=dict)


HarnessFactory = Callable[..., Harness]


@pytest.fixture
def make_harness() -> HarnessFactory:
    def factory(
        *,
        environment: str = "dev",
        backend_name: str = "instance",
        publisher: EventPublisher | None = None,
        notifier: ErrorNotifier | None = None,
        repository: CalculationRepository | None = None,
        verifier: FakeTokenVerifier | None = None,
        liveness: WorkerLiveness | None = None,
    ) -> Harness:
        publisher = publisher or InMemoryEventPublisher()
        notifier = notifier or LoggingErrorNotifier()
        repository = repository or InMemoryCalculationRepository()
        fake = verifier or FakeTokenVerifier()
        settings = Settings(
            environment=environment,
            backend_name=backend_name,
            allowed_origin=ORIGIN,
            cognito_user_pool_id="pool-id",
            cognito_app_client_id=APP_CLIENT_ID,
        )
        container = build_container(
            settings,
            event_publisher=publisher,
            error_notifier=notifier,
            repository=repository,
            token_verifier=fake,
            worker_liveness=liveness or StubLiveness(0.0),
        )
        client = TestClient(create_http_app(container), raise_server_exceptions=False)
        return Harness(client, container, publisher, notifier, repository, fake)

    return factory


@pytest.fixture
def harness(make_harness: HarnessFactory) -> Harness:
    return make_harness()
