"""Smoke test: health 200, 401 UNAUTHORIZED on both prefixes, retries; the load balancer name is masked."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

import smoke_test
from fakes import FakeFactory, Output, client_error
from iac_common import ScriptError
from mask import Masker

HOST = "api.example.test"
ALB = "alb-fake-0001.us-east-2.elb.amazonaws.com"
APP = "stk-useast2-oecalc-instance-app-dev"
UNAUTHORIZED_BODY = '{"error":{"code":"UNAUTHORIZED","message":"Unauthorized.","request_id":"r1"}}'


def response(status: int, body: str = "") -> smoke_test.CurlResult:
    return smoke_test.CurlResult(0, f"HTTP/2 {status}\r\ncontent-type: application/json\r\n\r\n{body}", "")


HEALTH = response(200, '{"status":"ok"}')
DENIED = response(401, UNAUTHORIZED_BODY)


class ScriptedCurl:
    """Answers the curl calls in order from a list of results; the last result repeats."""

    def __init__(self, *results: smoke_test.CurlResult) -> None:
        self.results = list(results)
        self.commands: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> smoke_test.CurlResult:
        self.commands.append(list(args))
        return self.results[min(len(self.commands), len(self.results)) - 1]


def run(curl: ScriptedCurl, tries: int = 3, sleeps: list[float] | None = None) -> None:
    smoke_test.run_smoke_test(HOST, ALB, curl=curl, sleep=(sleeps if sleeps is not None else []).append, tries=tries)


def test_health_and_both_denied_posts_pass_on_the_first_try(capsys: pytest.CaptureFixture[str]) -> None:
    curl = ScriptedCurl(HEALTH, DENIED, DENIED)
    run(curl)
    assert "attempt 1/3 passed" in capsys.readouterr().out
    health, instance_post, neutral_post = curl.commands
    assert health[health.index("--connect-to") + 1] == f"{HOST}:443:{ALB}:443"
    assert health[-1] == f"https://{HOST}/api/instance/v1/health"
    assert health[health.index("--request") + 1] == "GET"
    assert instance_post[-1] == f"https://{HOST}/api/instance/v1/add"
    assert neutral_post[-1] == f"https://{HOST}/api/v1/add"
    assert "--insecure" not in health
    assert "Authorization" not in " ".join(instance_post)


def test_a_health_check_that_is_not_200_fails() -> None:
    with pytest.raises(smoke_test.SmokeTestError, match="health answered 503, expected 200"):
        run(ScriptedCurl(response(503)), tries=1)


@pytest.mark.parametrize("status", [200, 403, 404, 500])
def test_a_post_that_does_not_answer_401_fails(status: int) -> None:
    with pytest.raises(smoke_test.SmokeTestError, match=f"POST /api/instance/v1/add answered {status}, expected 401"):
        run(ScriptedCurl(HEALTH, response(status)), tries=1)


@pytest.mark.parametrize("body", ["", "not json", "[]", '{"error":"x"}', '{"error":{"code":"FORBIDDEN"}}'])
def test_a_401_without_the_unauthorized_code_fails(body: str) -> None:
    with pytest.raises(smoke_test.SmokeTestError, match="without the error code UNAUTHORIZED"):
        run(ScriptedCurl(HEALTH, response(401, body)), tries=1)


def test_the_neutral_prefix_is_checked_too() -> None:
    with pytest.raises(smoke_test.SmokeTestError, match=r"POST /api/v1/add answered 502"):
        run(ScriptedCurl(HEALTH, DENIED, response(502)), tries=1)


def test_a_slow_first_use_is_retried_until_it_passes(capsys: pytest.CaptureFixture[str]) -> None:
    tls = smoke_test.CurlResult(60, "", "certificate problem")
    sleeps: list[float] = []
    run(ScriptedCurl(tls, response(503), HEALTH, DENIED, DENIED), tries=5, sleeps=sleeps)
    assert sleeps == [smoke_test.DEFAULT_INTERVAL_SECONDS] * 2
    assert "attempt 3/5 passed" in capsys.readouterr().out


def test_it_gives_up_after_the_tries_with_the_last_failure() -> None:
    sleeps: list[float] = []
    with pytest.raises(smoke_test.SmokeTestError, match=r"failed after 3 tries: GET .* answered 503"):
        run(ScriptedCurl(response(503)), tries=3, sleeps=sleeps)
    assert len(sleeps) == 2


@pytest.mark.parametrize(
    ("code", "message"),
    [(60, "TLS error"), (6, "does not resolve"), (7, "connection refused"), (28, "timed out"), (99, "curl failed")],
)
def test_curl_failures_have_a_meaning(code: int, message: str) -> None:
    with pytest.raises(smoke_test.SmokeTestError, match=message):
        smoke_test.parse_response(smoke_test.CurlResult(code, "", ""))


@pytest.mark.parametrize("stdout", ["", "x-header: y\n", "HTTP/2 abc\n"])
def test_a_response_without_a_status_is_an_error(stdout: str) -> None:
    with pytest.raises(smoke_test.SmokeTestError, match="no HTTP status"):
        smoke_test.parse_response(smoke_test.CurlResult(0, stdout, ""))


def test_the_status_and_the_body_are_split() -> None:
    assert smoke_test.parse_response(response(401, UNAUTHORIZED_BODY)) == (401, UNAUTHORIZED_BODY)


@pytest.mark.parametrize("value", [None, "", "  ", "None", "a/b", "https://x", "a b", "host:443"])
def test_a_bad_host_name_is_refused(value: str | None) -> None:
    with pytest.raises(smoke_test.SmokeTestError):
        smoke_test.validate_name("API_HOST_NAME", value)


def test_run_curl_wraps_a_timeout_and_a_missing_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(*args: Any, **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired("curl", 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(smoke_test.SmokeTestError, match="did not finish"):
        smoke_test.run_curl(["curl"])

    def missing(*args: Any, **kwargs: Any) -> None:
        raise FileNotFoundError("curl")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(smoke_test.SmokeTestError, match="could not be run"):
        smoke_test.run_curl(["curl"])


def test_run_curl_returns_the_process_result(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="HTTP/2 401\n", stderr="")
    )
    assert smoke_test.run_curl(["curl"]) == smoke_test.CurlResult(0, "HTTP/2 401\n", "")


class OutputsCfn:
    def __init__(self, outputs: list[dict[str, str]] | None = None, error: str | None = None) -> None:
        self.outputs = outputs if outputs is not None else [{"OutputKey": "LoadBalancerDnsName", "OutputValue": ALB}]
        self.error = error
        self.names: list[str] = []

    def describe_stacks(self, **kwargs: Any) -> dict[str, Any]:
        self.names.append(kwargs["StackName"])
        if self.error:
            raise client_error(self.error, operation="DescribeStacks")
        return {"Stacks": [{"Outputs": self.outputs}]}


def test_the_load_balancer_name_is_read_from_the_app_stack_and_masked(aws_tree: Path) -> None:
    cfn = OutputsCfn()
    out = Output()
    value = smoke_test.load_balancer_target("dev", FakeFactory(cloudformation=cfn), Masker(out), aws_tree)
    assert value == ALB
    assert cfn.names == [APP]
    assert out.lines == [f"::add-mask::{ALB}"]


def test_a_missing_output_or_a_read_error_is_a_named_failure(aws_tree: Path) -> None:
    with pytest.raises(ScriptError, match="no output LoadBalancerDnsName"):
        smoke_test.load_balancer_target("dev", FakeFactory(cloudformation=OutputsCfn([])), Masker(Output()), aws_tree)
    with pytest.raises(ScriptError, match="AccessDenied"):
        smoke_test.load_balancer_target(
            "dev", FakeFactory(cloudformation=OutputsCfn(error="AccessDenied")), Masker(Output()), aws_tree
        )


def test_main_passes_and_never_prints_the_load_balancer_name(
    aws_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = smoke_test.main(
        ["--env", "dev"],
        factory=FakeFactory(cloudformation=OutputsCfn()),
        curl=ScriptedCurl(HEALTH, DENIED, DENIED),
        aws_root=aws_tree,
        environ={"API_HOST_NAME": HOST},
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.splitlines()[0] == f"::add-mask::{ALB}"
    assert ALB not in "\n".join(captured.out.splitlines()[1:]) + captured.err


def test_main_fails_with_one_and_masks_the_name_in_the_message(
    aws_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = smoke_test.main(
        ["--env", "dev", "--tries", "1"],
        factory=FakeFactory(cloudformation=OutputsCfn()),
        curl=ScriptedCurl(response(503)),
        sleep=lambda _: None,
        aws_root=aws_tree,
        environ={"API_HOST_NAME": HOST},
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "FAIL: smoke test failed after 1 tries" in captured.err
    assert ALB not in captured.err


def test_main_without_the_api_host_name_fails_before_any_call(
    aws_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    curl = ScriptedCurl(HEALTH)
    code = smoke_test.main(["--env", "dev"], curl=curl, aws_root=aws_tree, environ={})
    assert code == 1
    assert "API_HOST_NAME is empty" in capsys.readouterr().err
    assert curl.commands == []


def test_main_input_errors_return_two_and_an_unexpected_error_is_hidden(
    aws_tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert smoke_test.main(["--env", "dev", "--tries", "0"], aws_root=aws_tree) == 2
    assert smoke_test.main(["--env", "staging"], aws_root=aws_tree) == 2
    assert smoke_test.main(["--help"], aws_root=aws_tree) == 0

    class Boom:
        def describe_stacks(self, **kwargs: Any) -> None:
            raise RuntimeError("detail 123456789012")

    code = smoke_test.main(
        ["--env", "dev"],
        factory=FakeFactory(cloudformation=Boom()),
        aws_root=aws_tree,
        environ={"API_HOST_NAME": HOST},
    )
    err = capsys.readouterr().err
    assert code == 1
    assert "RuntimeError" in err
    assert "123456789012" not in err


def test_the_terraform_path_reads_the_load_balancer_from_the_edge_unit(tmp_path: Path, aws_tree: Path) -> None:
    (tmp_path / "edge.json").write_text(f'{{"dns_name": {{"value": "{ALB}"}}}}', encoding="utf-8")
    curl = ScriptedCurl(HEALTH, DENIED, DENIED)
    argv = ["--env", "dev", "--tf-outputs", str(tmp_path)]
    assert smoke_test.main(argv, curl=curl, aws_root=aws_tree, environ={"API_HOST_NAME": HOST}) == 0
    assert f"{HOST}:443:{ALB}:443" in curl.commands[0]
