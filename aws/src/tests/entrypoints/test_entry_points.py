"""The `api` and `worker` entry points (task 6.3, Requirements 4.5, 9.1, 9.2)."""

import json
import logging
from typing import Any

import pytest

from calculator_aws.entrypoints import api, worker


def test_api_exits_non_zero_on_invalid_configuration(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    del env["COGNITO_APP_CLIENT_ID"]
    served: list[Any] = []
    monkeypatch.setattr("uvicorn.run", lambda *args, **kwargs: served.append(kwargs))

    with caplog.at_level(logging.CRITICAL):
        status = api.main(env)

    assert status == 1
    assert served == []
    assert "COGNITO_APP_CLIENT_ID" in caplog.text


def test_api_serves_over_https_on_8443(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    served: list[dict[str, Any]] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: served.append(kwargs))

    assert api.main(env) == 0

    (call,) = served
    assert call["port"] == 8443
    assert call["ssl_certfile"] == env["TLS_CERTIFICATE_FILE"]
    assert call["ssl_keyfile"] == env["TLS_KEY_FILE"]
    assert call["timeout_keep_alive"] > 60
    assert call["access_log"] is False


def test_worker_exits_non_zero_on_invalid_configuration(
    env: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    del env["LIFECYCLE_HOOK_NAME"]

    with caplog.at_level(logging.CRITICAL):
        assert worker.main(env) == 1

    assert "LIFECYCLE_HOOK_NAME" in caplog.text


def test_worker_runs_the_loop_with_the_container_handler(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[dict[str, Any]] = []

    class FakeLoop:
        def __init__(self, **kwargs: Any) -> None:
            runs.append(kwargs)

        def run(self) -> None:
            runs.append({"ran": True})

    installed: list[Any] = []
    monkeypatch.setattr(worker, "WorkerLoop", FakeLoop)
    monkeypatch.setattr(worker, "install_signal_handlers", installed.append)

    assert worker.main(env) == 0

    kwargs, ran = runs
    assert ran == {"ran": True}
    assert installed == [kwargs["stop"]]
    assert kwargs["handle"]("not json") is False


def test_aws_loggers_write_json_lines(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: None)
    del env["EVENT_BUS_NAME"]

    api.main(env)

    line = capsys.readouterr().out.strip().splitlines()[-1]
    assert json.loads(line)["level"] == "CRITICAL"
