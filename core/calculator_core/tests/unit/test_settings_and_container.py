"""Criteria 1.1, 4.5 and 4.6: settings from the environment and the core composition."""

from collections.abc import Mapping
from decimal import Decimal

import pytest

from calculator_core.adapters.outbound.in_memory.notifier import LoggingErrorNotifier
from calculator_core.adapters.outbound.in_memory.publisher import InMemoryEventPublisher
from calculator_core.adapters.outbound.in_memory.repository import InMemoryCalculationRepository
from calculator_core.application.ports.inbound import PerformCalculationCommand
from calculator_core.config.container import build_container
from calculator_core.config.settings import Settings
from calculator_core.domain.errors import CalculatorError, ConfigurationError
from calculator_core.domain.operation import Operation
from tests.fakes import FailingPublisher, FailingRepository, FakeTokenVerifier, StubLiveness

COGNITO = {"COGNITO_USER_POOL_ID": "pool-id", "COGNITO_APP_CLIENT_ID": "client-id"}


class _Notifier:
    def notify(self, event: object) -> None:
        return None


def _deployed(**overrides: str) -> Mapping[str, str]:
    return {"ENVIRONMENT": "dev", **COGNITO, **overrides}


def test_local_settings_build_with_no_variables() -> None:
    settings = Settings.from_env({})

    assert settings.environment == "local"
    assert settings.backend_name == "instance"
    assert settings.allowed_origin == "*"
    assert settings.log_level == "INFO"
    assert settings.cognito_user_pool_id == ""


def test_settings_read_every_variable() -> None:
    settings = Settings.from_env(
        _deployed(BACKEND_NAME="other", ALLOWED_ORIGIN="https://example.test", LOG_LEVEL="debug")
    )

    assert settings.environment == "dev"
    assert settings.backend_name == "other"
    assert settings.allowed_origin == "https://example.test"
    assert settings.cognito_user_pool_id == "pool-id"
    assert settings.cognito_app_client_id == "client-id"
    assert settings.log_level == "DEBUG"


@pytest.mark.parametrize("environment", ["", "staging", "LOCAL", "production"])
def test_unknown_environment_is_a_configuration_error(environment: str) -> None:
    with pytest.raises(ConfigurationError, match="ENVIRONMENT"):
        Settings.from_env({"ENVIRONMENT": environment})


@pytest.mark.parametrize("level", ["", "verbose", "5"])
def test_unknown_log_level_is_a_configuration_error(level: str) -> None:
    with pytest.raises(ConfigurationError, match="LOG_LEVEL"):
        Settings.from_env({"LOG_LEVEL": level})


@pytest.mark.parametrize("missing", sorted(COGNITO))
@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_deployed_environment_requires_each_cognito_value(missing: str, environment: str) -> None:
    env = {"ENVIRONMENT": environment, **COGNITO}
    del env[missing]

    with pytest.raises(ConfigurationError) as error:
        Settings.from_env(env)

    assert missing in str(error.value)


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_cognito_value_counts_as_missing(blank: str) -> None:
    with pytest.raises(ConfigurationError, match="COGNITO_APP_CLIENT_ID"):
        Settings.from_env(_deployed(COGNITO_APP_CLIENT_ID=blank))


def test_the_error_names_the_variable_and_never_a_value() -> None:
    with pytest.raises(ConfigurationError) as error:
        Settings.from_env({"ENVIRONMENT": "dev", "COGNITO_USER_POOL_ID": "secret-pool"})

    assert "secret-pool" not in str(error.value)
    assert isinstance(error.value, CalculatorError)
    assert error.value.code == "CONFIGURATION_ERROR"


def test_local_container_builds_with_in_memory_defaults() -> None:
    container = build_container(Settings.from_env({}))

    assert isinstance(container.event_publisher, InMemoryEventPublisher)
    assert isinstance(container.error_notifier, LoggingErrorNotifier)
    assert isinstance(container.repository, InMemoryCalculationRepository)
    assert container.worker_liveness.seconds_since_last_sign() == 0.0


def test_local_container_use_cases_share_the_same_adapters() -> None:
    container = build_container(Settings.from_env({}))

    command = PerformCalculationCommand(Operation.ADD, Decimal("1"), Decimal("2"), "corr")
    result = container.perform_calculation.execute(command)
    assert isinstance(container.event_publisher, InMemoryEventPublisher)
    assert [event.calculation_id for event in container.event_publisher.events] == [result.id]


@pytest.mark.parametrize(
    "component",
    ["event_publisher", "error_notifier", "repository", "token_verifier", "worker_liveness"],
)
def test_deployed_environment_rejects_each_local_adapter(component: str) -> None:
    overrides = {
        "token_verifier": FakeTokenVerifier(),
        "event_publisher": FailingPublisher(),
        "error_notifier": _Notifier(),
        "repository": FailingRepository(),
        "worker_liveness": StubLiveness(0.0),
    }
    del overrides[component]

    with pytest.raises(ConfigurationError) as error:
        build_container(Settings.from_env(_deployed()), **overrides)  # type: ignore[arg-type]

    assert component in str(error.value)


def test_deployed_environment_accepts_explicit_adapters() -> None:
    publisher = FailingPublisher()
    container = build_container(
        Settings.from_env(_deployed()),
        event_publisher=publisher,
        error_notifier=_Notifier(),
        repository=FailingRepository(),
        token_verifier=FakeTokenVerifier(),
        worker_liveness=StubLiveness(0.0),
    )

    assert container.event_publisher is publisher


def test_backend_name_override_is_honoured_by_the_container() -> None:
    container = build_container(Settings.from_env({"BACKEND_NAME": "other"}))

    assert container.settings.backend_name == "other"


@pytest.mark.parametrize(
    "origin",
    [None, "", "*", "http://front.example", "https://", "front.example", "https://a.example/path"],
)
def test_prod_requires_an_https_origin(origin: str | None) -> None:
    env = {"ENVIRONMENT": "prod", **COGNITO}
    if origin is not None:
        env["ALLOWED_ORIGIN"] = origin

    with pytest.raises(ConfigurationError) as error:
        Settings.from_env(env)

    assert "ALLOWED_ORIGIN" in str(error.value)


def test_prod_accepts_an_https_origin() -> None:
    env = {"ENVIRONMENT": "prod", "ALLOWED_ORIGIN": "https://front.example", **COGNITO}

    assert Settings.from_env(env).allowed_origin == "https://front.example"


@pytest.mark.parametrize("environment", ["local", "dev"])
def test_star_origin_stays_allowed_outside_prod(environment: str) -> None:
    env = {"ENVIRONMENT": environment, "ALLOWED_ORIGIN": "*", **COGNITO}

    assert Settings.from_env(env).allowed_origin == "*"


def test_prod_origin_error_never_echoes_the_value() -> None:
    env = {"ENVIRONMENT": "prod", "ALLOWED_ORIGIN": "http://secret-host.example", **COGNITO}

    with pytest.raises(ConfigurationError) as error:
        Settings.from_env(env)

    assert "secret-host" not in str(error.value)


def test_local_token_verifier_vouches_for_the_configured_client() -> None:
    settings = Settings.from_env({"COGNITO_APP_CLIENT_ID": "local-client"})
    container = build_container(settings)

    assert container.token_verifier.verify("any-token") == {
        "token_use": "id",
        "aud": "local-client",
    }
