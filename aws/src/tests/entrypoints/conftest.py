"""Shared environment of the entry point tests: a complete variable set with fake values."""

from pathlib import Path

import pytest

APP_CLIENT_ID = "app-client-test"
TABLE = "history-test"
INDEX = "by-occurred-at"
BUS = "evb-test"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    certificate = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    certificate.write_text("certificate")
    key.write_text("key")
    return {
        "ENVIRONMENT": "dev",
        "COGNITO_USER_POOL_ID": "us-east-2_AbCdEf123",
        "COGNITO_APP_CLIENT_ID": APP_CLIENT_ID,
        "AWS_REGION": "us-east-2",
        "HISTORY_TABLE_NAME": TABLE,
        "HISTORY_INDEX_NAME": INDEX,
        "EVENT_BUS_NAME": BUS,
        "HEARTBEAT_FILE": str(tmp_path / "heartbeat"),
        "TLS_CERTIFICATE_FILE": str(certificate),
        "TLS_KEY_FILE": str(key),
        "HISTORY_QUEUE_URL": "https://sqs.us-east-2.amazonaws.com/000000000000/history-test",
        "AUTOSCALING_GROUP_NAME": "asg-test",
        "LIFECYCLE_HOOK_NAME": "asgh-test",
    }
