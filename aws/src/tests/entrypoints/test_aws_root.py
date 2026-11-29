"""AWS composition root and the API application it builds (task 6.3, Requirements 4, 6, 9)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from calculator_aws.adapters.outbound.cognito_token_verifier import CognitoTokenVerifier
from calculator_aws.adapters.outbound.dynamodb_repository import DynamoDbCalculationRepository
from calculator_aws.adapters.outbound.eventbridge import EventBridgePublisher
from calculator_aws.adapters.outbound.file_liveness import FileHeartbeat, FileWorkerLiveness
from calculator_aws.config import aws_root
from calculator_aws.config.aws_root import load_api_runtime, load_worker_runtime
from calculator_core.config.http_app import create_http_app
from calculator_core.domain.errors import AuthenticationError, ConfigurationError
from tests.entrypoints.conftest import APP_CLIENT_ID, BUS, INDEX, TABLE

API_VARIABLES = ["TLS_CERTIFICATE_FILE", "TLS_KEY_FILE"]
WORKER_VARIABLES = ["HISTORY_QUEUE_URL", "AUTOSCALING_GROUP_NAME", "LIFECYCLE_HOOK_NAME"]
COMMON_VARIABLES = [
    "COGNITO_USER_POOL_ID",
    "COGNITO_APP_CLIENT_ID",
    "AWS_REGION",
    "HISTORY_TABLE_NAME",
    "HISTORY_INDEX_NAME",
    "EVENT_BUS_NAME",
    "HEARTBEAT_FILE",
]


class StubVerifier:
    def __init__(self, user_pool_id: str, region: str) -> None:
        pass

    def verify(self, token: str) -> dict[str, Any]:
        if token != "good":
            raise AuthenticationError("Unauthorized.")
        return {"token_use": "id", "aud": APP_CLIENT_ID}


@pytest.fixture
def aws() -> Iterator[None]:
    with mock_aws():
        boto3.client("events", region_name="us-east-2").create_event_bus(Name=BUS)
        boto3.client("dynamodb", region_name="us-east-2").create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "id", "AttributeType": "S"},
                {"AttributeName": "record_type", "AttributeType": "S"},
                {"AttributeName": "occurred_at_id", "AttributeType": "S"},
            ],
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": INDEX,
                    "KeySchema": [
                        {"AttributeName": "record_type", "KeyType": "HASH"},
                        {"AttributeName": "occurred_at_id", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )
        yield


@pytest.fixture
def client(env: dict[str, str], aws: None, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(aws_root, "CognitoTokenVerifier", StubVerifier)
    return TestClient(create_http_app(load_api_runtime(env).container))


GOOD = {"Authorization": "Bearer good"}


@pytest.mark.parametrize("name", COMMON_VARIABLES + API_VARIABLES)
def test_api_start_without_a_variable_fails_naming_it(env: dict[str, str], name: str) -> None:
    del env[name]

    with pytest.raises(ConfigurationError, match=name):
        load_api_runtime(env)


@pytest.mark.parametrize("name", COMMON_VARIABLES + WORKER_VARIABLES)
def test_worker_start_without_a_variable_fails_naming_it(env: dict[str, str], name: str) -> None:
    del env[name]

    with pytest.raises(ConfigurationError, match=name):
        load_worker_runtime(env)


def test_blank_value_counts_as_missing_and_is_never_printed(env: dict[str, str]) -> None:
    env["EVENT_BUS_NAME"] = "   "

    with pytest.raises(ConfigurationError, match="EVENT_BUS_NAME") as info:
        load_api_runtime(env)

    assert "   " not in str(info.value)


def test_missing_certificate_file_fails_without_printing_the_path(env: dict[str, str]) -> None:
    env["TLS_KEY_FILE"] = str(Path(env["TLS_KEY_FILE"]).with_name("absent.pem"))

    with pytest.raises(ConfigurationError, match="TLS_KEY_FILE") as info:
        load_api_runtime(env)

    assert "absent" not in str(info.value)


def test_runtime_wires_the_aws_adapters(env: dict[str, str]) -> None:
    runtime = load_worker_runtime(env)
    container = runtime.container

    assert isinstance(container.repository, DynamoDbCalculationRepository)
    assert isinstance(container.event_publisher, EventBridgePublisher)
    assert isinstance(container.token_verifier, CognitoTokenVerifier)
    assert isinstance(container.worker_liveness, FileWorkerLiveness)
    assert container.settings.backend_name == "instance"


def test_requests_without_a_token_answer_401_on_both_prefixes(client: TestClient) -> None:
    for prefix in ("/api/instance/v1", "/api/v1"):
        post = client.post(f"{prefix}/add", json={"a": 1, "b": 2})
        get = client.get(f"{prefix}/history")
        assert (post.status_code, get.status_code) == (401, 401)
        assert post.json()["error"]["code"] == "UNAUTHORIZED"


def test_invalid_token_answers_401(client: TestClient) -> None:
    headers = {"Authorization": "Bearer x"}
    response = client.post("/api/v1/add", json={"a": 1, "b": 2}, headers=headers)

    assert response.status_code == 401


def test_calculation_goes_through_the_real_adapters(client: TestClient) -> None:
    response = client.post("/api/instance/v1/add", json={"a": 1, "b": 2}, headers=GOOD)

    assert response.status_code == 200
    assert response.json()["backend"] == "instance"


def test_health_follows_the_heartbeat_file(client: TestClient, env: dict[str, str]) -> None:
    health = "/api/instance/v1/health"
    assert client.get(health).status_code == 503

    FileHeartbeat(env["HEARTBEAT_FILE"]).beat()
    assert client.get(health).status_code == 200
