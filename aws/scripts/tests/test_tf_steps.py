"""Steps of the Terraform path: bundle publication, NAT switch from the unit outputs, plan check and IaC selector."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import bundle
import cfn_deploy
import cfn_destroy
import front_checks
import tf_nat
import tf_steps
from fakes import FakeFactory, Output, client_error
from iac_common import ScriptError, read_registry
from support import REAL_AWS

REPO = str(read_registry(REAL_AWS)["repository"])
ROOT = REAL_AWS.parent
NOON = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)  # 12:00 in America/Panama
NIGHT = datetime(2026, 12, 15, 3, 0, tzinfo=UTC)  # 22:00 in America/Panama


class S3:
    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.keys: list[str] = []

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        self.keys.append(kwargs["Key"])
        if self.error:
            raise client_error(self.error, operation="HeadObject")
        return {}


def publish(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str, s3: S3, mode: str = "deploy") -> str:
    built = bundle.Bundle(key, "a" * 64, tmp_path / "b.tar.gz")
    monkeypatch.setattr(bundle, "publish", lambda env, **kwargs: built)
    monkeypatch.setattr(bundle, "build", lambda env, **kwargs: built)
    monkeypatch.setattr(tf_steps, "read_bucket", lambda *args: "fake-bucket")
    env_file = tmp_path / "github_env"
    tf_steps.publish_bundle(mode, environ={"GITHUB_ENV": str(env_file)}, factory=FakeFactory(s3=s3), emit=Output())
    return env_file.read_text(encoding="utf-8")


def test_the_bundle_is_published_and_handed_to_the_compute_unit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    s3 = S3()
    written = publish(monkeypatch, tmp_path, f"{REPO}/dev/abc.tar.gz", s3)
    assert written == f"TG_BUNDLE_KEY={REPO}/dev/abc.tar.gz\nTG_BUNDLE_SHA256={'a' * 64}\n"
    assert s3.keys == [f"{REPO}/dev/abc.tar.gz"]
    (tmp_path / "github_env").unlink()
    publish(monkeypatch, tmp_path, f"{REPO}/dev/abc.tar.gz", s3, mode="review-only")
    assert len(s3.keys) == 1  # a review uploads and reads nothing


@pytest.mark.parametrize(
    ("key", "error", "message"),
    [(f"{REPO}/prod/abc.tar.gz", None, "another environment"), (f"{REPO}/dev/abc.tar.gz", "404", "is missing")],
)
def test_a_wrong_or_missing_bundle_stops_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str, error: str | None, message: str
) -> None:
    with pytest.raises(ScriptError, match=message):
        publish(monkeypatch, tmp_path, key, S3(error))
    assert not (tmp_path / "github_env").exists()


def outputs_dir(tmp_path: Path, **units: dict[str, str]) -> Path:
    for unit, values in units.items():
        data = {name: {"value": value} for name, value in values.items()}
        (tmp_path / f"{unit.replace('_', '-')}.json").write_text(json.dumps(data), encoding="utf-8")
    return tmp_path


def test_nat_on_uses_the_function_of_the_unit_and_respects_the_night(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(cfn_deploy, "nat_on", lambda client, env, outputs, emit: calls.append(outputs))
    directory = outputs_dir(tmp_path, nat_scheduler={"function_name": "fnc-fake"})
    factory = FakeFactory(**{"lambda": object()})
    tf_nat.nat_on(directory, factory=factory, emit=Output(), clock=lambda: NOON)
    assert calls == [{cfn_deploy.SWITCH_OUTPUT: "fnc-fake"}]
    with pytest.raises(front_checks.FrontCheckError, match="nightly"):
        tf_nat.nat_on(directory, factory=factory, emit=Output(), clock=lambda: NIGHT)
    with pytest.raises(ScriptError, match="no NAT switch"):
        tf_nat.nat_on(tmp_path / "empty", factory=factory, emit=Output(), clock=lambda: NOON)


def test_nat_off_waits_through_the_switch_and_refuses_a_gateway_without_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(cfn_destroy, "nat_off", lambda lam, ec2, fn, vpc, sleep, emit: calls.append((fn, vpc)))
    live = [0]
    monkeypatch.setattr(cfn_destroy, "live_nat_count", lambda ec2, vpc: live[0])
    factory = FakeFactory(**{"lambda": object(), "ec2": object()})
    directory = outputs_dir(tmp_path, network={"vpc_id": "vpc-fake"}, nat_scheduler={"function_name": "fnc-fake"})
    tf_nat.nat_off(directory, factory=factory, emit=Output(), clock=lambda: NOON)
    assert calls == [("fnc-fake", "vpc-fake")]
    (directory / "nat-scheduler.json").write_text("{}", encoding="utf-8")
    tf_nat.nat_off(directory, factory=factory, emit=Output(), clock=lambda: NOON)  # no switch, no live gateway
    live[0] = 1
    with pytest.raises(ScriptError, match="live NAT"):
        tf_nat.nat_off(directory, factory=factory, emit=Output(), clock=lambda: NOON)
    tf_nat.nat_off(tmp_path / "empty", factory=factory, emit=Output(), clock=lambda: NOON)  # nothing applied


def test_main_reports_a_refusal_without_a_traceback(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert tf_nat.main(["on", "--outputs", str(tmp_path)], factory=FakeFactory()) == 1
    assert "refused:" in capsys.readouterr().err


def test_nat_off_refuses_before_the_morning_schedules(tmp_path: Path) -> None:
    directory = outputs_dir(tmp_path, network={"vpc_id": "vpc-fake"})
    early = datetime(2026, 12, 14, 12, 45, tzinfo=UTC)  # 07:45 in America/Panama
    with pytest.raises(ScriptError, match="morning NAT schedules"):
        tf_nat.nat_off(directory, factory=FakeFactory(), emit=Output(), clock=lambda: early, before_destroy=True)


def test_a_destroy_tolerates_a_half_written_dependency_and_a_deploy_does_not() -> None:
    common = ROOT / "aws" / "terraform" / "environments" / "common"
    for unit in ("alarms", "compute", "edge", "nat-scheduler"):
        text = (common / f"{unit}.hcl").read_text(encoding="utf-8")
        assert text.count('dependency "') == text.count('mock_outputs_merge_strategy_with_state  = "shallow"'), unit
        assert 'get_env("TG_DESTROY", "false") == "true" ? ["apply"] : []' in text, unit


CHECK = ROOT / ".github" / "actions" / "tf-units" / "check.jq"


def check(actions: list[str], destroy: bool = False) -> str:
    plan = {"format_version": "1.2", "resource_changes": [{"address": "a.b", "type": "t", "change": {}}]}
    plan["resource_changes"][0]["change"] = {"actions": actions}  # type: ignore[index]
    jq = shutil.which("jq")
    assert jq, "jq is needed (present on the runner)"
    command = [jq, "-r", "--argjson", "destroy", json.dumps(destroy), "-f", str(CHECK)]
    return subprocess.run(command, input=json.dumps(plan), capture_output=True, text=True, check=True).stdout  # noqa: S603


@pytest.mark.parametrize("actions", [["delete"], ["delete", "create"], ["create", "delete"], ["forget"]])
def test_a_deploy_plan_that_deletes_replaces_or_forgets_is_blocked(actions: list[str]) -> None:
    assert check(actions).startswith("BLOCKED ")


@pytest.mark.parametrize(("actions", "blocked"), [(["delete"], False), (["create"], True), (["forget"], True)])
def test_a_destroy_plan_may_only_delete(actions: list[str], blocked: bool) -> None:
    assert check(actions, destroy=True).startswith("BLOCKED ") == blocked


@pytest.mark.parametrize("actions", [["create"], ["update"]])
def test_a_deploy_plan_with_creates_and_updates_passes(actions: list[str]) -> None:
    assert check(actions) == f"{actions[0]} a.b t\n"


@pytest.mark.parametrize(
    ("workflow", "tool", "target", "ok"),
    [
        ("deploy.yml", "cloudformation", "prod", True),
        ("deploy.yml", "terraform", "dev", True),
        ("deploy.yml", "terraform", "prod", False),
        ("deploy.yml", "cdk", "dev", False),
        ("destroy-dev.yml", "terraform", "dev", True),
        ("destroy-dev.yml", "cdk", "dev", False),
    ],
)
def test_the_first_step_refuses_an_unsupported_selector(workflow: str, tool: str, target: str, ok: bool) -> None:
    yaml = pytest.importorskip("yaml")
    loaded = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
    script = next(iter(loaded["jobs"].values()))["steps"][0]["run"]
    bash = shutil.which("bash")
    assert bash
    env = {"IAC_TOOL": tool, "TARGET": target}
    done = subprocess.run([bash, "-c", script], env=env, capture_output=True, check=False)  # noqa: S603
    assert (done.returncode == 0) == ok
