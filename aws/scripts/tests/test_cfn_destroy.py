"""Destroy DEV: plan by default, refusals, order of the steps, DELETE_FAILED report and masking."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

import cfn_destroy
from cfn_deploy import STACK_TYPE
from deploy_world import stack_names
from fakes import FakeFactory, Output, client_error
from iac_common import ScriptError
from mask import Masker

FOUNDATION, APP = stack_names("dev")
VPC = "vpc-0fakevpc00000001"
SWITCH = "fnc-useast2-oecalc-instance-natswitch-dev"
ALB_BUCKET = "fake-alb-logs-bucket-0001"
NESTED_ARN = "arn:aws:cloudformation:us-east-2:123456789012:stack/nested-app/0fake"
FOUNDATION_NESTED = "arn:aws:cloudformation:us-east-2:123456789012:stack/nested-data/0fake"


class DestroyCfn:
    """Two root stacks that delete after some polls; resources per stack for the plan and the failure report."""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.status: dict[str, str | None] = {FOUNDATION: "CREATE_COMPLETE", APP: "UPDATE_COMPLETE"}
        self.outputs: dict[str, dict[str, str]] = {
            FOUNDATION: {"VpcId": VPC, "SwitchFunctionName": SWITCH},
            APP: {"AlbLogsBucketName": ALB_BUCKET},
        }
        self.fail: dict[str, str] = {}
        self.resources: dict[str, list[dict[str, Any]]] = {
            FOUNDATION: [
                {
                    "LogicalResourceId": "DataStack",
                    "ResourceType": "AWS::CloudFormation::Stack",
                    "PhysicalResourceId": FOUNDATION_NESTED,
                    "ResourceStatus": "DELETE_FAILED",
                },
            ],
            FOUNDATION_NESTED: [
                {
                    "LogicalResourceId": "KeyDev",
                    "ResourceType": "AWS::KMS::Key",
                    "PhysicalResourceId": "k",
                    "ResourceStatus": "DELETE_FAILED",
                    "ResourceStatusReason": f"denied for arn:aws:kms:us-east-2:123456789012:key/x in {ALB_BUCKET}",
                },
                {
                    "LogicalResourceId": "Table",
                    "ResourceType": "AWS::DynamoDB::Table",
                    "PhysicalResourceId": "t",
                    "ResourceStatus": "DELETE_COMPLETE",
                },
            ],
            APP: [
                {
                    "LogicalResourceId": "AppStack",
                    "ResourceType": "AWS::CloudFormation::Stack",
                    "PhysicalResourceId": NESTED_ARN,
                    "ResourceStatus": "DELETE_FAILED",
                },
            ],
            NESTED_ARN: [
                {
                    "LogicalResourceId": "AlbLogsBucket",
                    "ResourceType": "AWS::S3::Bucket",
                    "PhysicalResourceId": "b",
                    "ResourceStatus": "DELETE_FAILED",
                },
            ],
        }
        self.pages = False

    def describe_stacks(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["StackName"]
        status = self.status.get(name)
        if status is None:
            raise client_error("ValidationError", f"Stack with id {name} does not exist", "DescribeStacks")
        if status == "DELETE_IN_PROGRESS":
            final = self.fail.get(name)
            self.status[name] = final or None
            if final is None:
                raise client_error("ValidationError", f"Stack with id {name} does not exist", "DescribeStacks")
            status = final
            self.status[name] = final
            return {"Stacks": [self._stack(name, "DELETE_FAILED")]}
        return {"Stacks": [self._stack(name, status)]}

    def _stack(self, name: str, status: str) -> dict[str, Any]:
        values = self.outputs.get(name, {})
        return {
            "StackName": name,
            "StackStatus": status,
            "Outputs": [{"OutputKey": k, "OutputValue": v} for k, v in values.items()],
        }

    def delete_stack(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["StackName"]
        self.events.append("delete_stack:" + ("foundation" if name == FOUNDATION else "app"))
        self.status[name] = "DELETE_IN_PROGRESS"
        return {}

    def list_stack_resources(self, **kwargs: Any) -> dict[str, Any]:
        items = self.resources.get(kwargs["StackName"], [])
        if self.pages and not kwargs.get("NextToken") and len(items) > 1:
            return {"StackResourceSummaries": items[:1], "NextToken": "n"}
        if self.pages and kwargs.get("NextToken"):
            items = items[1:]
        return {"StackResourceSummaries": items}


class Ec2:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.live = 1
        self.off_after = 0
        self.stuck = False

    def turn_off(self) -> None:
        self.off_after = 2

    def describe_nat_gateways(self, **kwargs: Any) -> dict[str, Any]:
        if self.off_after and not self.stuck:
            self.off_after -= 1
            if self.off_after == 0:
                self.live = 0
        return {"NatGateways": [{"NatGatewayId": f"nat-{i}"} for i in range(self.live)]}


class SwitchLambda:
    def __init__(self, events: list[str], ec2: Ec2) -> None:
        self.events, self.ec2 = events, ec2
        self.outcome = "off"
        self.function_error: str | None = None
        self.error: str | None = None
        self.raw: bytes | None = None
        self.calls: list[dict[str, Any]] = []

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        self.events.append("nat_off")
        if self.error:
            raise client_error(self.error, operation="Invoke")
        self.ec2.turn_off()
        body = self.raw if self.raw is not None else json.dumps({"action": "off", "outcome": self.outcome}).encode()
        response: dict[str, Any] = {"Payload": io.BytesIO(body)}
        if self.function_error:
            response["FunctionError"] = self.function_error
        return response


class Bucket:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.batches = [[("a", "1"), ("b", "2")]]
        self.markers = 1
        self.errors: list[str] | None = None
        self.list_error: str | None = None
        self.deleted: list[Any] = []
        self.forever = False

    def list_object_versions(self, **kwargs: Any) -> dict[str, Any]:
        if self.list_error:
            raise client_error(self.list_error, operation="ListObjectVersions")
        if self.forever:
            return {"Versions": [{"Key": "k", "VersionId": "v"}]}
        if not self.batches:
            return {}
        batch = self.batches[0]
        return {"Versions": [{"Key": k, "VersionId": v} for k, v in batch], "DeleteMarkers": []}

    def delete_objects(self, **kwargs: Any) -> dict[str, Any]:
        self.events.append("empty_bucket")
        self.deleted.append(kwargs["Delete"]["Objects"])
        if self.errors:
            return {"Errors": [{"Key": "a"}]}
        if self.batches:
            self.batches.pop(0)
        return {}


class World:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.cfn = DestroyCfn(self.events)
        self.ec2 = Ec2(self.events)
        self.lam = SwitchLambda(self.events, self.ec2)
        self.s3 = Bucket(self.events)
        self.factory = FakeFactory(cloudformation=self.cfn, ec2=self.ec2, s3=self.s3, **{"lambda": self.lam})
        self.out = Output()
        self.sleeps: list[float] = []

    def run(self, mode: str, env: str = "dev") -> cfn_destroy.DestroyResult:
        return cfn_destroy.destroy(
            env, mode=mode, factory=self.factory, emit=self.out, sleep=self.sleeps.append, masker=Masker(self.out)
        )


@pytest.fixture
def world() -> World:
    return World()


def test_plan_lists_roots_nested_stacks_and_resources_and_changes_nothing(world: World) -> None:
    result = world.run("plan")
    text = world.out.text
    assert world.events == []
    assert not result.executed
    assert "app root: exists" in text and "foundation root: exists" in text
    assert "nested stack: foundation root > DataStack" in text
    assert "resource: foundation root > DataStack > KeyDev (AWS::KMS::Key)" in text
    assert "NAT gateways live (would be turned off and awaited): 1" in text
    assert "1 log bucket(s)" in text
    assert VPC not in text.replace(f"::add-mask::{VPC}", "")
    assert result.summary[0].startswith("Destroy plan for dev")


def test_plan_with_missing_roots_and_paged_resources(world: World) -> None:
    world.cfn.status[APP] = None
    world.cfn.pages = True
    world.run("plan")
    assert "app root: does not exist" in world.out.text
    assert "0 log bucket(s)" in world.out.text


def test_plan_caps_the_listing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cfn_destroy, "MAX_LISTED", 2)
    world.run("plan")
    assert "more resources not listed" in world.out.text


def test_plan_without_foundation_has_no_nat_line(world: World) -> None:
    world.cfn.status[FOUNDATION] = None
    world.run("plan")
    assert "NAT gateways live" not in world.out.text


@pytest.mark.parametrize("env", ["prod", "staging"])
def test_only_dev_is_destroyed(world: World, env: str) -> None:
    with pytest.raises(ScriptError, match="only dev"):
        world.run("destroy", env)
    assert world.events == []


def test_unknown_mode_is_refused(world: World) -> None:
    with pytest.raises(ScriptError, match="unknown mode"):
        world.run("apply")


def test_destroy_order_nat_off_then_bucket_then_app_then_foundation(world: World) -> None:
    result = world.run("destroy")
    assert world.events == ["nat_off", "empty_bucket", "delete_stack:app", "delete_stack:foundation"]
    assert result.executed
    assert json.loads(world.lam.calls[0]["Payload"]) == {"action": "off"}
    assert world.lam.calls[0]["FunctionName"] == SWITCH
    assert "app root deleted" in world.out.text and "foundation root deleted" in world.out.text
    assert world.sleeps  # waited for the NAT and for the stacks


def test_values_are_masked_before_any_line_shows_them(world: World) -> None:
    world.run("destroy")
    lines = world.out.lines
    for value in (VPC, ALB_BUCKET):
        first_mask = lines.index(f"::add-mask::{value}")
        assert not any(value in line for line in lines[:first_mask])
        assert not any(value in line for line in lines if not line.startswith("::add-mask::"))


def test_empty_bucket_and_no_switch_steps_are_skipped(world: World) -> None:
    world.cfn.outputs[FOUNDATION] = {"SwitchFunctionName": "none"}
    world.cfn.outputs[APP] = {}
    world.run("destroy")
    assert world.events == ["delete_stack:app", "delete_stack:foundation"]
    assert "NAT step skipped" in world.out.text


def test_missing_roots_are_skipped(world: World) -> None:
    world.cfn.status[APP] = None
    world.cfn.status[FOUNDATION] = None
    world.run("destroy")
    assert world.events == []
    assert "app root does not exist" in world.out.text


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        (lambda w: setattr(w.lam, "outcome", "skipped"), "outcome skipped"),
        (lambda w: setattr(w.lam, "function_error", "Unhandled"), "NAT switch returned an error"),
        (lambda w: setattr(w.lam, "error", "AccessDeniedException"), "AccessDeniedException"),
        (lambda w: setattr(w.lam, "raw", b"not json"), "without an outcome"),
        (lambda w: setattr(w.ec2, "stuck", True), "timed out waiting for the NAT"),
    ],
)
def test_nat_failures_stop_before_any_deletion(world: World, setup: Any, message: str) -> None:
    setup(world)
    with pytest.raises(ScriptError, match=message):
        world.run("destroy")
    assert not any(event.startswith("delete_stack") for event in world.events)


def test_bucket_is_emptied_in_passes(world: World) -> None:
    world.s3.batches = [[("a", "1")], [("b", "2")]]
    world.run("destroy")
    assert len(world.s3.deleted) == 2
    assert "log bucket empty (2 versions" in world.out.text


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        (lambda w: setattr(w.s3, "errors", ["x"]), "could not be deleted"),
        (lambda w: setattr(w.s3, "list_error", "AccessDenied"), "AccessDenied"),
        (lambda w: setattr(w.s3, "forever", True), "maximum number of passes"),
    ],
)
def test_bucket_failures_stop_before_stack_deletion(
    world: World, setup: Any, message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cfn_destroy, "MAX_EMPTY_PASSES", 3)
    setup(world)
    with pytest.raises(ScriptError, match=message):
        world.run("destroy")
    assert not any(event.startswith("delete_stack") for event in world.events)


def test_a_bucket_that_is_gone_is_fine(world: World) -> None:
    world.s3.list_error = "NoSuchBucket"
    world.run("destroy")
    assert "log bucket does not exist" in world.out.text


def test_delete_failed_reports_nested_stack_resource_and_scrubbed_reason(world: World) -> None:
    world.cfn.fail[APP] = "DELETE_FAILED"
    with pytest.raises(ScriptError, match="app root ended in DELETE_FAILED"):
        world.run("destroy")
    text = world.out.text
    assert "DELETE_FAILED in app root > AppStack: AlbLogsBucket (AWS::S3::Bucket)" in text
    assert "no reason given" in text
    assert "delete_stack:foundation" not in world.events


def test_delete_failed_reason_never_shows_identifiers(world: World) -> None:
    world.cfn.fail[FOUNDATION] = "DELETE_FAILED"
    with pytest.raises(ScriptError, match="foundation root ended"):
        world.run("destroy")
    shown = "\n".join(line for line in world.out.lines if not line.startswith("::add-mask::"))
    assert "foundation root > DataStack: KeyDev (AWS::KMS::Key): denied for ***" in shown
    for secret in ("arn:aws", "123456789012", ALB_BUCKET):
        assert secret not in shown
    assert "Table" not in shown  # only failed resources


def test_delete_failed_without_a_failed_resource_still_says_so(world: World) -> None:
    world.cfn.fail[APP] = "DELETE_FAILED"
    world.cfn.resources[APP] = []
    with pytest.raises(ScriptError):
        world.run("destroy")
    assert "no failed resource found" in world.out.text


def test_a_failure_status_other_than_delete_failed_stops(world: World) -> None:
    class Rollback(DestroyCfn):
        def describe_stacks(self, **kwargs: Any) -> dict[str, Any]:
            if self.status.get(kwargs["StackName"]) == "DELETE_IN_PROGRESS":
                return {"Stacks": [self._stack(kwargs["StackName"], "UPDATE_ROLLBACK_FAILED")]}
            return super().describe_stacks(**kwargs)

    world.cfn = Rollback(world.events)
    world.factory.clients["cloudformation"] = world.cfn
    with pytest.raises(ScriptError, match="was not deleted: the stack ended in UPDATE_ROLLBACK_FAILED"):
        world.run("destroy")


def test_delete_stack_error_names_the_code_only(world: World) -> None:
    def refuse(**kwargs: Any) -> dict[str, Any]:
        raise client_error("AccessDenied", f"not allowed on {ALB_BUCKET}", "DeleteStack")

    world.cfn.delete_stack = refuse  # type: ignore[method-assign]
    with pytest.raises(ScriptError) as caught:
        world.run("destroy")
    assert "AccessDenied" in str(caught.value) and ALB_BUCKET not in str(caught.value)


def test_foundation_is_refused_while_the_app_root_exists(world: World) -> None:
    masker = Masker(world.out)
    with pytest.raises(ScriptError, match="app root still exists"):
        cfn_destroy.delete_foundation_if_app_gone(
            world.cfn,
            app_name=APP,
            foundation_name=FOUNDATION,
            sleep=world.sleeps.append,
            emit=world.out,
            masker=masker,
        )
    assert world.events == []


def test_read_failures_do_not_leak(world: World) -> None:
    world.cfn.resources[APP] = [
        {"LogicalResourceId": "A", "ResourceType": STACK_TYPE, "PhysicalResourceId": "arn-loop-value-1"}
    ]
    world.cfn.resources["arn-loop-value-1"] = world.cfn.resources[APP]
    with pytest.raises(ScriptError, match="nesting is deeper"):
        world.run("plan")


def test_live_nat_read_error_is_named(world: World) -> None:
    def boom(**kwargs: Any) -> dict[str, Any]:
        raise client_error("UnauthorizedOperation", operation="DescribeNatGateways")

    world.ec2.describe_nat_gateways = boom  # type: ignore[method-assign]
    with pytest.raises(ScriptError, match="UnauthorizedOperation"):
        world.run("plan")


# --- main -------------------------------------------------------------------------------------------


def main(world: World, *args: str, tmp_path: Path, extra: dict[str, str] | None = None) -> int:
    environ = {"GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"), **(extra or {})}
    return cfn_destroy.main(
        ["--env", "dev", *args], environ=environ, factory=world.factory, sleep=world.sleeps.append, emit=world.out
    )


def test_main_defaults_to_plan_and_writes_the_summary(world: World, tmp_path: Path) -> None:
    assert main(world, tmp_path=tmp_path) == 0
    assert world.events == []
    assert (tmp_path / "summary.md").read_text("utf-8").startswith("Destroy plan for dev")


def test_main_destroy_succeeds(world: World, tmp_path: Path) -> None:
    assert main(world, "--mode", "destroy", tmp_path=tmp_path) == 0
    assert "delete_stack:foundation" in world.events


def test_main_refuses_prod_with_exit_1(world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cfn_destroy.main(["--env", "prod", "--mode", "destroy"], environ={}, factory=world.factory, emit=world.out)
    assert code == 1
    assert "only dev" in capsys.readouterr().err
    assert world.events == []


def test_main_scrubs_masked_values_from_errors(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world.s3.list_error = "AccessDenied"
    world.cfn.fail[APP] = "DELETE_FAILED"
    assert main(world, "--mode", "destroy", tmp_path=tmp_path) == 1
    assert ALB_BUCKET not in capsys.readouterr().err


def test_main_unexpected_error_names_only_the_class(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world.cfn.describe_stacks = lambda **kwargs: (_ for _ in ()).throw(RuntimeError(ALB_BUCKET))  # type: ignore[method-assign]
    assert main(world, tmp_path=tmp_path) == 1
    err = capsys.readouterr().err
    assert "RuntimeError" in err and ALB_BUCKET not in err
