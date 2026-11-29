"""AWS composition root: reads the environment and wires the AWS adapters (the only place).

Environment variables (the bootstrap of task 12.2 and the template of task 13.1 use these
names; a missing or blank one fails the process at start naming the variable, never its value):

| Variable | Used by | Meaning |
|---|---|---|
| ENVIRONMENT | both | `local`, `dev` or `prod` (core settings) |
| BACKEND_NAME | both | backend name in API answers, default `instance` (core settings) |
| ALLOWED_ORIGIN | both | CORS origin; `https://` in prod (core settings) |
| COGNITO_USER_POOL_ID | both | user pool whose keys verify the tokens (core settings) |
| COGNITO_APP_CLIENT_ID | both | expected token audience (core settings) |
| LOG_LEVEL | both | application log level, default `INFO` (core settings) |
| AWS_REGION | both | region of every AWS client |
| HISTORY_TABLE_NAME | both | DynamoDB history table |
| HISTORY_INDEX_NAME | both | newest-first index of the table |
| EVENT_BUS_NAME | both | event bus for `CalculationPerformed` and `InternalErrorOccurred` |
| HEARTBEAT_FILE | both | tmpfs file the worker touches and the health check reads |
| TLS_CERTIFICATE_FILE | api | certificate (PEM) served on port 8443 |
| TLS_KEY_FILE | api | private key (PEM) of that certificate |
| HISTORY_QUEUE_URL | worker | SQS history queue |
| AUTOSCALING_GROUP_NAME | worker | group of the termination hook |
| LIFECYCLE_HOOK_NAME | worker | `asgh-useast2-oecalc-instance-drain-<env>` |
| OTEL_SDK_DISABLED | api | `true` turns tracing off; tracing also needs `ENVIRONMENT=prod` |
| OTEL_TRACES_SAMPLER_ARG | api | trace sampling ratio from 0 to 1, default `0.05` |
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from calculator_aws.adapters.outbound.autoscaling_lifecycle import AutoScalingLifecycle
from calculator_aws.adapters.outbound.clients import build_client, build_worker_client
from calculator_aws.adapters.outbound.cognito_token_verifier import CognitoTokenVerifier
from calculator_aws.adapters.outbound.dynamodb_repository import DynamoDbCalculationRepository
from calculator_aws.adapters.outbound.eventbridge import (
    EventBridgeErrorNotifier,
    EventBridgePublisher,
)
from calculator_aws.adapters.outbound.file_liveness import FileHeartbeat, FileWorkerLiveness
from calculator_aws.adapters.outbound.instance_metadata import InstanceMetadata
from calculator_aws.adapters.outbound.sqs_queue import SqsQueue
from calculator_aws.config.tracing import Tracing
from calculator_core.application.ports.outbound import (
    CalculationRepository,
    EventPublisher,
    TokenVerifier,
)
from calculator_core.config.container import Container, build_container
from calculator_core.config.settings import Settings
from calculator_core.domain.errors import ConfigurationError

API_PORT = 8443


@dataclass(frozen=True)
class ApiRuntime:
    container: Container
    certificate_file: str
    key_file: str


@dataclass(frozen=True)
class WorkerRuntime:
    container: Container
    queue: SqsQueue
    lifecycle: AutoScalingLifecycle
    metadata: InstanceMetadata
    heartbeat: FileHeartbeat


def load_api_runtime(
    env: Mapping[str, str] = os.environ, tracing: Tracing | None = None
) -> ApiRuntime:
    container = _build(env, tracing)
    return ApiRuntime(
        container=container,
        certificate_file=_existing_file(env, "TLS_CERTIFICATE_FILE"),
        key_file=_existing_file(env, "TLS_KEY_FILE"),
    )


def load_worker_runtime(env: Mapping[str, str] = os.environ) -> WorkerRuntime:
    container = _build(env)
    region = _required(env, "AWS_REGION")
    return WorkerRuntime(
        container=container,
        queue=SqsQueue(build_worker_client("sqs", region), _required(env, "HISTORY_QUEUE_URL")),
        lifecycle=AutoScalingLifecycle(
            build_worker_client("autoscaling", region),
            _required(env, "AUTOSCALING_GROUP_NAME"),
            _required(env, "LIFECYCLE_HOOK_NAME"),
        ),
        metadata=InstanceMetadata(),
        heartbeat=FileHeartbeat(_required(env, "HEARTBEAT_FILE")),
    )


def _build(env: Mapping[str, str], tracing: Tracing | None = None) -> Container:
    settings = Settings.from_env(env)
    region = _required(env, "AWS_REGION")
    bus = _required(env, "EVENT_BUS_NAME")
    events = build_client("events", region)
    publisher: EventPublisher = EventBridgePublisher(events, bus)
    repository: CalculationRepository = DynamoDbCalculationRepository(
        build_client("dynamodb", region),
        _required(env, "HISTORY_TABLE_NAME"),
        _required(env, "HISTORY_INDEX_NAME"),
    )
    verifier: TokenVerifier = CognitoTokenVerifier(settings.cognito_user_pool_id, region)
    if tracing is not None:
        publisher = tracing.wrap_event_publisher(publisher)
        repository = tracing.wrap_repository(repository)
        verifier = tracing.wrap_token_verifier(verifier)
    return build_container(
        settings,
        event_publisher=publisher,
        error_notifier=EventBridgeErrorNotifier(events, bus),
        repository=repository,
        token_verifier=verifier,
        worker_liveness=FileWorkerLiveness(_required(env, "HEARTBEAT_FILE")),
    )


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"Environment variable {name} is required.")
    return value


def _existing_file(env: Mapping[str, str], name: str) -> str:
    value = _required(env, name)
    if not Path(value).is_file():
        raise ConfigurationError(f"The file named by {name} does not exist.")
    return value
