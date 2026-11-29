"""Builds the HTTP application from the container (the only place that joins both)."""

from fastapi import FastAPI

from calculator_core.adapters.inbound.http.app import HttpDependencies, create_app
from calculator_core.config.container import Container
from calculator_core.config.settings import LOCAL_ENVIRONMENT

SERVICE_NAME = "calculator-api"


def create_http_app(container: Container) -> FastAPI:
    settings = container.settings
    return create_app(
        HttpDependencies(
            perform_calculation=container.perform_calculation,
            list_history=container.list_history,
            error_notifier=container.error_notifier,
            token_verifier=container.token_verifier,
            worker_liveness=container.worker_liveness,
            service_name=SERVICE_NAME,
            environment=settings.environment,
            backend_name=settings.backend_name,
            allowed_origin=settings.allowed_origin,
            cognito_app_client_id=settings.cognito_app_client_id,
            allow_anonymous=settings.environment == LOCAL_ENVIRONMENT,
        )
    )
