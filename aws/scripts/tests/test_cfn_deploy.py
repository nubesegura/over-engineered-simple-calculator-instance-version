"""Two-root deploy: status table, order, change sets, modes, NAT, night window, prod stack policies, masking."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import EndpointConnectionError

import bundle
import cfn_deploy
from deploy_world import BUCKET, SHA, World
from fakes import FakeFactory, FakeRunner, Output, client_error
from iac_common import ScriptError
from mask import Masker
from support import FAKE_ACCOUNT, REAL_AWS, fake_outputs

POOL = "us-east-2_FakePool1"
CLIENT = "fakeclientid0123456789abcd"
EMAIL = "owner-fake@example.org"
NOON = datetime(2026, 12, 19, 18, 0, tzinfo=UTC)  # 13:00 in Panama


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def environ(**overrides: str) -> dict[str, str]:
    values = {
        "AWS_REGION": "us-east-2",
        "SUPPORT_EMAIL": EMAIL,
        "ALLOWED_ORIGIN": "https://web.example.org",
        "COGNITO_USER_POOL_ID": POOL,
        "COGNITO_APP_CLIENT_ID": CLIENT,
        "GITHUB_RUN_ID": "4242",
        "GITHUB_RUN_ATTEMPT": "1",
    }
    values.update(overrides)
    return values


def run_deploy(
    world: World,
    aws_tree: Path,
    out: Output | None = None,
    *,
    env: str = "dev",
    mode: str = "deploy",
    variables: dict[str, str] | None = None,
    now: datetime = NOON,
) -> cfn_deploy.DeployResult:
    if variables is None:
        variables = environ(**({"PROD_NESTED_POLICY_REHEARSAL": "passed"} if env == "prod" else {}))
    return cfn_deploy.deploy(
        env,
        mode=mode,
        environ=variables,
        factory=world.factory,
        runner=FakeRunner(),
        emit=out or Output(),
        sleep=world.sleep,
        guard=world.guard,
        packager=world.packager,
        verifier=world.verifier,
        bundle_step=world.bundle_step,
        now=lambda: now,
        aws_root=aws_tree,
    )


def subsequence(events: list[str], wanted: list[str]) -> bool:
    iterator = iter(events)
    return all(item in iterator for item in wanted)


def parameters(world: World, stack: str) -> dict[str, str]:
    return {p["ParameterKey"]: p["ParameterValue"] for p in world.cfn.created[stack]["Parameters"]}


# -- order and parameters -----------------------------------------------------------------------


def test_a_first_dev_deploy_runs_the_steps_in_order(world: World, aws_tree: Path) -> None:
    result = run_deploy(world, aws_tree)
    assert subsequence(
        world.events,
        [
            "bundle",
            "package:foundation",
            "create_change_set:foundation",
            "guard:foundation",
            "verify:foundation",
            "execute:foundation",
            "nat_on",
            "package:app",
            "create_change_set:app",
            "guard:app",
            "verify:app",
            "execute:app",
        ],
    )
    assert world.events.count("nat_on") == 1  # the foundation did not exist: no NAT step before it
    assert result.executed == {"foundation": True, "app": True}
    assert world.cfn.created[world.foundation]["ChangeSetType"] == "CREATE"
    assert world.cfn.created[world.foundation]["IncludeNestedStacks"] is True


def test_an_existing_dev_environment_gets_the_nat_before_each_change_set(world: World, aws_tree: Path) -> None:
    world.cfn.status[world.foundation] = world.cfn.status[world.app] = "UPDATE_COMPLETE"
    run_deploy(world, aws_tree)
    assert world.events.index("nat_on") < world.events.index("create_change_set:foundation")
    assert world.events.count("nat_on") == 2
    assert world.events[::-1].index("nat_on") > world.events[::-1].index("create_change_set:app")
    assert world.cfn.created[world.foundation]["ChangeSetType"] == "UPDATE"


def test_the_app_receives_the_foundation_outputs_as_typed_parameters_and_the_bundle(
    world: World, aws_tree: Path
) -> None:
    run_deploy(world, aws_tree)
    app = parameters(world, world.app)
    for key, value in fake_outputs().items():
        if key in app:
            assert app[key] == value or key == "SwitchFunctionName"
    assert app["NatGatewayId"] == "none"  # the sentinel, never an empty typed parameter
    assert app["BundleSha256"] == SHA
    assert app["BundleKey"].endswith("/0123abc.tar.gz")
    assert "SessionLogGroupName" not in app
    assert app["ArtifactsBucketName"] == BUCKET
    assert all(value != "" for key, value in app.items() if key != "WebAclArn")
    foundation = parameters(world, world.foundation)
    assert foundation["SupportEmail"] == EMAIL
    assert "BundleKey" not in foundation


def test_an_unchanged_foundation_is_not_executed_and_the_app_still_runs(world: World, aws_tree: Path) -> None:
    world.cfn.status[world.foundation] = "UPDATE_COMPLETE"
    world.cfn.changes["foundation"] = None
    out = Output()
    result = run_deploy(world, aws_tree, out)
    assert result.executed == {"foundation": False, "app": True}
    assert "execute:foundation" not in world.events
    assert "delete_change_set:foundation" in world.events
    assert "foundation: no changes" in out.lines


def test_the_bundle_is_published_before_any_stack_change(world: World, aws_tree: Path) -> None:
    run_deploy(world, aws_tree)
    first_stack_event = min(i for i, e in enumerate(world.events) if e.startswith(("package:", "create_")))
    assert world.events.index("bundle") < first_stack_event


# -- the status table (ADR 0008) --------------------------------------------------------------


@pytest.mark.parametrize("status", [None, "REVIEW_IN_PROGRESS"])
def test_no_stack_and_an_empty_shell_are_created(world: World, aws_tree: Path, status: str | None) -> None:
    world.cfn.status[world.foundation] = status
    run_deploy(world, aws_tree)
    assert world.cfn.created[world.foundation]["ChangeSetType"] == "CREATE"


@pytest.mark.parametrize("status", sorted(cfn_deploy.OK_TO_DEPLOY))
def test_a_complete_stack_is_updated(world: World, aws_tree: Path, status: str) -> None:
    world.cfn.status[world.foundation] = status
    run_deploy(world, aws_tree)
    assert world.cfn.created[world.foundation]["ChangeSetType"] == "UPDATE"


def test_a_rollback_complete_stack_is_deleted_and_created_again(world: World, aws_tree: Path) -> None:
    world.cfn.status[world.foundation] = "ROLLBACK_COMPLETE"
    run_deploy(world, aws_tree)
    assert subsequence(world.events, ["delete_stack:foundation", "create_change_set:foundation", "execute:foundation"])
    assert world.cfn.created[world.foundation]["ChangeSetType"] == "CREATE"


@pytest.mark.parametrize(
    "status",
    [
        "CREATE_IN_PROGRESS",
        "UPDATE_IN_PROGRESS",
        "DELETE_IN_PROGRESS",
        "ROLLBACK_FAILED",
        "DELETE_FAILED",
        "UPDATE_ROLLBACK_FAILED",
        "UPDATE_FAILED",
        "CREATE_FAILED",
        "UPDATE_ROLLBACK_IN_PROGRESS",
    ],
)
def test_an_in_progress_or_failed_stack_stops_the_deploy_without_deleting_anything(
    world: World, aws_tree: Path, status: str
) -> None:
    world.cfn.status[world.foundation] = status
    with pytest.raises(ScriptError, match=status):
        run_deploy(world, aws_tree)
    assert not [e for e in world.events if e.startswith(("create_", "delete_", "execute"))]


def test_a_failed_execution_stops_before_the_app(world: World, aws_tree: Path) -> None:
    world.cfn.exec_final = "ROLLBACK_COMPLETE"
    with pytest.raises(ScriptError, match="ROLLBACK_COMPLETE"):
        run_deploy(world, aws_tree)
    assert "create_change_set:app" not in world.events


def test_a_change_set_that_fails_for_another_reason_stops_and_hides_the_bucket(world: World, aws_tree: Path) -> None:
    world.cfn.changes["foundation"] = None
    world.cfn.failed_reason = f"Template at s3://{BUCKET}/x is invalid for arn:aws:s3:::{BUCKET} {FAKE_ACCOUNT}"
    with pytest.raises(ScriptError) as raised:
        run_deploy(world, aws_tree)
    assert BUCKET not in str(raised.value) and FAKE_ACCOUNT not in str(raised.value)
    assert "delete_change_set:foundation" in world.events


def test_a_change_set_that_cannot_be_created_names_the_error_code_only(world: World, aws_tree: Path) -> None:
    world.cfn.change_set_error = "AccessDenied"
    with pytest.raises(ScriptError, match="cannot create the foundation change set: AccessDenied"):
        run_deploy(world, aws_tree)


def test_the_guard_refusal_stops_the_run_and_nothing_is_executed(world: World, aws_tree: Path) -> None:
    world.guard_refusal = "Remove is not allowed: DataStack/HistoryTable"
    with pytest.raises(cfn_deploy.GuardRefusalError, match="HistoryTable"):
        run_deploy(world, aws_tree)
    assert not [e for e in world.events if e.startswith("execute")]


@pytest.mark.parametrize(("status", "kind"), [(None, "CREATE"), ("UPDATE_COMPLETE", "UPDATE")])
def test_an_executed_change_set_already_removed_is_not_a_failure(
    world: World, aws_tree: Path, status: str | None, kind: str
) -> None:
    world.cfn.status[world.foundation] = world.cfn.status[world.app] = status
    world.cfn.executed_set_error = "ChangeSetNotFound"
    world.cfn.in_progress_polls = 0  # the execution is already over at the first status read
    assert run_deploy(world, aws_tree).executed == {"foundation": True, "app": True}
    assert world.cfn.created[world.app]["ChangeSetType"] == kind


def test_another_error_after_the_execution_is_still_refused(world: World, aws_tree: Path) -> None:
    world.cfn.executed_set_error = "AccessDenied"
    with pytest.raises(ScriptError, match="cannot read the change set: AccessDenied"):
        run_deploy(world, aws_tree)
    assert "create_change_set:app" not in world.events


def test_a_removed_change_set_does_not_make_the_old_status_the_result(world: World) -> None:
    world.cfn.status[world.foundation] = "UPDATE_COMPLETE"
    world.cfn.pending["set"] = world.foundation
    world.cfn.executed = {"set"}
    world.cfn.executed_set_error = "ChangeSetNotFound"
    before = ("UPDATE_COMPLETE", "0")
    with pytest.raises(ScriptError, match="timed out"):
        cfn_deploy._wait_execution_started(world.cfn, world.foundation, "set", before, world.sleep)
    world.cfn.updated[world.foundation] = 1  # the same status, updated again: the new result
    cfn_deploy._wait_execution_started(world.cfn, world.foundation, "set", before, world.sleep)


# -- the guard that wraps cfn_guard --------------------------------------------------------------


def test_the_real_guard_refuses_a_replacement_and_removes_the_empty_root(world: World, aws_tree: Path) -> None:
    world.cfn.status[world.foundation] = "REVIEW_IN_PROGRESS"
    world.cfn.nested_changes = [("Modify", "HistoryTable", "AWS::DynamoDB::Table", "True")]
    guard = cfn_deploy.make_guard(world.sleep)
    world.cfn.pending["set"] = world.foundation
    world.cfn.changes["foundation"] = [("Modify", "DataStack", cfn_deploy.STACK_TYPE, "False")]
    with pytest.raises(cfn_deploy.GuardRefusalError, match="HistoryTable"):
        guard(world.cfn, stack_name=world.foundation, change_set_name="set")
    assert "delete_stack:foundation" in world.events


def test_a_change_set_already_gone_still_removes_the_empty_shell(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def gone(**kwargs: object) -> None:
        raise client_error("ChangeSetNotFound", operation="DeleteChangeSet")

    monkeypatch.setattr(world.cfn, "delete_change_set", gone)
    world.cfn.status[world.foundation] = "REVIEW_IN_PROGRESS"
    cfn_deploy._discard(world.cfn, world.foundation, "set", "CREATE")
    assert world.events == ["delete_stack:foundation"]


# -- modes --------------------------------------------------------------------------------------


def test_review_only_creates_and_deletes_the_change_sets_and_executes_nothing(world: World, aws_tree: Path) -> None:
    world.cfn.status[world.foundation] = "UPDATE_COMPLETE"
    out = Output()
    result = run_deploy(world, aws_tree, out, mode="review-only")
    assert result.stopped_after == "change sets"
    assert not [e for e in world.events if e.startswith("execute") or e in ("nat_on",)]
    assert world.events.count("delete_change_set:foundation") == 1
    assert world.events.count("delete_change_set:app") == 1
    assert not [e for e in world.events if e.startswith("policy:")]
    assert len(world.ec2.rules) == 2 and "revoke" not in world.events
    assert any(line.startswith("foundation: Add DataStack") for line in result.summary)
    assert "foundation: Add: " not in " ".join(result.summary)
    assert any("DataStack: Add KeyProd AWS::KMS::Key replacement=False" in line for line in result.summary)


def test_the_deploy_empties_the_default_security_group_once(world: World, aws_tree: Path) -> None:
    first = run_deploy(world, aws_tree)
    assert "default security group locked: 1 ingress and 1 egress rules removed" in first.summary
    assert world.ec2.rules == []
    assert world.ec2.tags["Name"] == "sgp-useast2-oecalc-instance-default-dev" and len(world.ec2.tags) == 6
    assert subsequence(world.events, ["execute:foundation", "revoke", "create_change_set:app"])
    second = run_deploy(world, aws_tree)
    assert "default security group locked: 0 ingress and 0 egress rules removed" in second.summary
    assert world.events.count("revoke") == 2


@pytest.mark.parametrize(
    "groups",
    [[], [{"GroupName": "other", "VpcId": "vpc-1"}], [{"GroupName": "default", "VpcId": "vpc-2"}]],
    ids=["none", "not-default", "other-vpc"],
)
def test_an_unexpected_group_is_refused_untouched(world: World, groups: list[dict[str, str]]) -> None:
    world.ec2.describe_security_groups = lambda **_: {"SecurityGroups": groups}  # type: ignore[method-assign]
    with pytest.raises(ScriptError, match="exactly one is expected"):
        cfn_deploy.lock_default_security_group(world.ec2, "vpc-1", "name", {})
    assert "revoke" not in world.events and not hasattr(world.ec2, "tags")


def test_review_only_before_the_first_create_says_the_app_cannot_be_built_and_deletes_the_shell(
    world: World, aws_tree: Path
) -> None:
    result = run_deploy(world, aws_tree, mode="review-only")
    assert any("cannot be built yet" in line for line in result.summary)
    assert "delete_stack:foundation" in world.events
    assert "bundle" not in world.events


def test_review_only_builds_the_bundle_only_when_the_app_can_be_reviewed(world: World, aws_tree: Path) -> None:
    world.cfn.status[world.foundation] = "UPDATE_COMPLETE"
    run_deploy(world, aws_tree, mode="review-only")
    assert world.events.count("bundle") == 1


def test_evidence_adds_one_count_line_per_root(world: World, aws_tree: Path) -> None:
    world.cfn.status[world.foundation] = "UPDATE_COMPLETE"
    result = run_deploy(world, aws_tree, mode="evidence")
    lines = [line for line in result.summary if line.startswith("evidence ")]
    assert lines[0].startswith("evidence foundation: Add=2")
    assert lines[1].startswith("evidence app: Add=2")


def test_review_only_is_allowed_in_prod_without_the_rehearsal_and_evidence_is_not(
    tmp_path: Path, aws_tree: Path
) -> None:
    prod = World(tmp_path, "prod")
    run_deploy(prod, aws_tree, env="prod", mode="review-only", variables=environ())
    assert not [e for e in prod.events if e.startswith("execute")]
    with pytest.raises(ScriptError, match="only available for dev"):
        run_deploy(prod, aws_tree, env="prod", mode="evidence", variables=environ())


def test_an_unknown_mode_and_an_unknown_environment_are_refused(world: World, aws_tree: Path) -> None:
    with pytest.raises(ScriptError, match="unknown mode"):
        run_deploy(world, aws_tree, mode="apply")
    with pytest.raises(ScriptError, match="unknown environment"):
        run_deploy(world, aws_tree, env="qa")


# -- night window, rehearsal gate, session document ---------------------------------------------


@pytest.mark.parametrize(
    ("utc", "refused"),
    [
        (datetime(2026, 12, 20, 2, 49, tzinfo=UTC), False),  # 21:49 Panama
        (datetime(2026, 12, 20, 2, 50, tzinfo=UTC), True),  # 21:50
        (datetime(2026, 12, 20, 3, 0, tzinfo=UTC), True),  # 22:00
        (datetime(2026, 12, 20, 3, 9, tzinfo=UTC), True),  # 22:09
        (datetime(2026, 12, 20, 3, 10, tzinfo=UTC), False),  # 22:10
    ],
)
def test_a_dev_deploy_does_not_start_in_the_night_window(
    world: World, aws_tree: Path, utc: datetime, refused: bool
) -> None:
    if refused:
        with pytest.raises(ScriptError, match="21:50 and 22:10 America/Panama"):
            run_deploy(world, aws_tree, now=utc)
        assert world.events == []
    else:
        run_deploy(world, aws_tree, now=utc)


def test_the_night_window_does_not_apply_to_a_review_or_to_prod(world: World, tmp_path: Path, aws_tree: Path) -> None:
    night = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)
    run_deploy(world, aws_tree, mode="review-only", now=night)
    run_deploy(World(tmp_path, "prod"), aws_tree, env="prod", now=night)


@pytest.mark.parametrize("value", ["", "no", "Passed"])
def test_prod_refuses_to_start_without_the_dev_rehearsal(tmp_path: Path, aws_tree: Path, value: str) -> None:
    prod = World(tmp_path, "prod")
    with pytest.raises(ScriptError, match="PROD_NESTED_POLICY_REHEARSAL"):
        run_deploy(prod, aws_tree, env="prod", variables=environ(PROD_NESTED_POLICY_REHEARSAL=value))
    assert prod.events == []


# -- the NAT switch -----------------------------------------------------------------------------


def nat(world: World, env: str = "dev", **outputs: str) -> bool:
    values = {"SwitchFunctionName": "fnc-fake-natswitch-dev", **outputs}
    return cfn_deploy.nat_on(world.lam, env, values, Output())


def test_the_switch_is_invoked_with_action_on(world: World) -> None:
    assert nat(world) is True
    call = world.lam.calls[0]
    assert call["FunctionName"] == "fnc-fake-natswitch-dev"
    assert json.loads(call["Payload"]) == {"action": "on"}
    assert call["InvocationType"] == "RequestResponse"


@pytest.mark.parametrize(("env", "name"), [("prod", "fnc-fake"), ("dev", "none"), ("dev", "")])
def test_no_switch_is_invoked_in_prod_or_without_one(world: World, env: str, name: str) -> None:
    assert nat(world, env, SwitchFunctionName=name) is False
    assert world.lam.calls == []


@pytest.mark.parametrize(
    ("payload", "function_error", "error", "match"),
    [
        (b'{"action": "on", "outcome": "refused"}', None, None, "outcome refused"),
        (b"not json", None, None, "without an outcome"),
        (b"{}", None, None, "without an outcome"),
        (b'{"outcome": "on"}', "Unhandled", None, "returned an error"),
        (b'{"outcome": "on"}', None, "AccessDenied", "cannot invoke the NAT switch: AccessDenied"),
    ],
)
def test_a_switch_that_does_not_turn_the_gateway_on_stops_the_deploy(
    world: World, payload: bytes, function_error: str | None, error: str | None, match: str
) -> None:
    world.lam.payload, world.lam.function_error, world.lam.error = payload, function_error, error
    with pytest.raises(ScriptError, match=match):
        nat(world)


def test_a_refusing_switch_stops_the_deploy_before_the_app(world: World, aws_tree: Path) -> None:
    world.lam.payload = b'{"outcome": "refused"}'
    with pytest.raises(ScriptError, match="refused"):
        run_deploy(world, aws_tree)
    assert "create_change_set:app" not in world.events


# -- prod stack policies (R15) ------------------------------------------------------------------


def prod_world(tmp_path: Path) -> World:
    return World(tmp_path, "prod")


def policy_file(name: str) -> dict[str, Any]:
    policy: dict[str, Any] = json.loads((REAL_AWS / "cloudformation" / "templates" / name).read_text(encoding="utf-8"))
    return policy


def denied_ids(policy: dict[str, Any]) -> set[str]:
    denied: set[str] = set()
    for statement in policy["Statement"]:
        actions = statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
        if statement["Effect"] == "Deny" and {"Update:Replace", "Update:Delete"} <= set(actions):
            denied |= {item.removeprefix("LogicalResourceId/") for item in statement["Resource"]}
    return denied


def test_the_prod_deploy_sets_the_versioned_policies_after_the_foundation_and_reads_them_back(
    tmp_path: Path, aws_tree: Path
) -> None:
    prod = prod_world(tmp_path)
    out = Output()
    run_deploy(prod, aws_tree, out, env="prod")
    assert subsequence(
        prod.events, ["execute:foundation", f"policy:{prod.foundation}", "policy:DataStack", "create_change_set:app"]
    )
    assert json.loads(prod.cfn.policies[prod.foundation]) == policy_file("stack-policy-foundation-prod.json")
    assert json.loads(prod.cfn.policies["nested-DataStack"]) == policy_file("stack-policy-data-prod.json")
    assert prod.app not in prod.cfn.policies
    assert not hasattr(prod.cfn, "update_termination_protection")  # R15: no termination protection
    assert "nat_on" not in prod.events
    assert any("stack policy attached to the root and DataStack" in line for line in out.lines)


def test_dev_deploy_sets_no_policy(world: World, aws_tree: Path) -> None:
    run_deploy(world, aws_tree)
    assert world.cfn.policies == {}


def test_the_prod_policy_files_deny_replace_and_delete_of_the_protected_logical_ids() -> None:
    assert {"HistoryTable", "KeyProd", "BackupVault"} <= denied_ids(policy_file("stack-policy-data-prod.json"))
    assert "DataStack" in denied_ids(policy_file("stack-policy-foundation-prod.json"))
    data = (REAL_AWS / "cloudformation" / "templates" / "nested" / "data.yaml").read_text(encoding="utf-8")
    for logical in ("HistoryTable", "KeyProd", "BackupVault"):
        assert f"\n  {logical}:\n" in data


def test_a_policy_that_lacks_a_protected_logical_id_is_detected() -> None:
    broken = policy_file("stack-policy-data-prod.json")
    broken["Statement"][1]["Resource"].remove("LogicalResourceId/BackupVault")
    assert {"HistoryTable", "KeyProd", "BackupVault"} - denied_ids(broken) == {"BackupVault"}


def test_the_registry_and_the_policy_files_agree() -> None:
    registry = json.loads((REAL_AWS / "cloudformation" / "templates" / "stacks.json").read_text(encoding="utf-8"))
    mapping = registry["prodStackPolicies"]["foundation"]
    nested = {item["logicalId"] for item in registry["roots"]["foundation"]["nestedStacks"]}
    assert set(mapping) - {"root"} <= nested
    for name in mapping.values():
        assert (REAL_AWS / "cloudformation" / "templates" / name).is_file()
    assert set(registry["prodStackPolicies"]) <= {"foundation", "app"}


def test_a_refused_policy_shows_the_aws_message_without_identifiers(tmp_path: Path, aws_tree: Path) -> None:
    prod = prod_world(tmp_path)
    prod.cfn.policy_error["nested-DataStack"] = (
        "ValidationError",
        f"Stack arn:aws:cloudformation:us-east-2:{FAKE_ACCOUNT}:stack/x/1 is not valid for {FAKE_ACCOUNT}",
    )
    with pytest.raises(ScriptError) as raised:
        run_deploy(prod, aws_tree, env="prod")
    text = str(raised.value)
    assert "cannot set the stack policy of DataStack: ValidationError: Stack *** is not valid" in text
    assert FAKE_ACCOUNT not in text and "arn:aws" not in text
    assert "create_change_set:app" not in prod.events


def test_a_nested_stack_that_is_still_cleaning_up_is_waited_for(tmp_path: Path, aws_tree: Path) -> None:
    prod = prod_world(tmp_path)
    prod.cfn.nested_status["nested-DataStack"] = ["UPDATE_COMPLETE_CLEANUP_IN_PROGRESS", "UPDATE_COMPLETE"]
    run_deploy(prod, aws_tree, env="prod")
    assert prod.sleeps.count(cfn_deploy.SETTLE_SECONDS) == 1
    assert "policy:DataStack" in prod.events


def test_a_nested_stack_that_never_settles_or_vanishes_stops_the_deploy(tmp_path: Path, aws_tree: Path) -> None:
    prod = prod_world(tmp_path)
    prod.cfn.nested_status["nested-DataStack"] = ["UPDATE_IN_PROGRESS"]
    with pytest.raises(ScriptError, match="timed out waiting for the stack of DataStack"):
        run_deploy(prod, aws_tree, env="prod")
    gone = prod_world(tmp_path)
    with pytest.raises(ScriptError, match="does not exist"):
        cfn_deploy._settle(gone.cfn, gone.app, "DataStack", gone.sleep)


def test_a_policy_that_reads_back_different_stops_the_deploy(tmp_path: Path, aws_tree: Path) -> None:
    prod = prod_world(tmp_path)
    original = prod.cfn.get_stack_policy
    prod.cfn.get_stack_policy = lambda **kw: {**original(**kw), "StackPolicyBody": '{"Statement": []}'}  # type: ignore[method-assign]
    with pytest.raises(ScriptError, match="read back differs"):
        run_deploy(prod, aws_tree, env="prod")


def test_an_empty_read_back_and_invalid_json_stop_the_deploy(tmp_path: Path, aws_tree: Path) -> None:
    prod = prod_world(tmp_path)
    prod.cfn.get_stack_policy = lambda **kw: {}  # type: ignore[method-assign]
    with pytest.raises(ScriptError, match="read back differs"):
        run_deploy(prod, aws_tree, env="prod")
    other = prod_world(tmp_path)
    other.cfn.get_stack_policy = lambda **kw: {"StackPolicyBody": "{not json"}  # type: ignore[method-assign]
    with pytest.raises(ScriptError, match="not valid JSON"):
        run_deploy(other, aws_tree, env="prod")


def test_a_registry_without_the_foundation_policy_or_a_missing_file_stops_a_prod_deploy(
    tmp_path: Path, aws_tree: Path
) -> None:
    registry_path = aws_tree / "cloudformation" / "templates" / "stacks.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    del registry["prodStackPolicies"]["foundation"]["root"]
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    with pytest.raises(ScriptError, match="lacks prodStackPolicies for foundation"):
        run_deploy(prod_world(tmp_path), aws_tree, env="prod")
    registry["prodStackPolicies"]["foundation"]["root"] = "missing.json"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    with pytest.raises(ScriptError, match="cannot read the stack policy file"):
        run_deploy(prod_world(tmp_path), aws_tree, env="prod")


def test_a_nested_stack_missing_from_the_root_is_reported(tmp_path: Path, aws_tree: Path) -> None:
    prod = prod_world(tmp_path)
    prod.cfn.nested[prod.foundation] = ["NetworkStack"]
    with pytest.raises(ScriptError, match="nested stack not found in the root stack: DataStack"):
        run_deploy(prod, aws_tree, env="prod")


# -- the dev rehearsal --------------------------------------------------------------------------


def rehearse(world: World, aws_tree: Path, out: Output | None = None) -> list[str]:
    return cfn_deploy.check_nested_policy(
        "dev", factory=world.factory, emit=out or Output(), sleep=world.sleep, aws_root=aws_tree
    )


def test_the_rehearsal_sets_the_prod_policy_reads_it_back_and_restores_allow_all(world: World, aws_tree: Path) -> None:
    world.cfn.status[world.foundation] = "UPDATE_COMPLETE"
    lines = rehearse(world, aws_tree)
    assert lines == ["DataStack: prod policy set and read back", "DataStack: allow-all restored"]
    assert world.events == ["policy:DataStack", "policy:DataStack"]
    assert json.loads(world.cfn.policies["nested-DataStack"]) == json.loads(cfn_deploy.ALLOW_ALL_POLICY)
    assert world.foundation not in world.cfn.policies


def test_the_rehearsal_restores_allow_all_when_the_policy_is_refused_and_shows_the_message(
    world: World, aws_tree: Path
) -> None:
    world.cfn.status[world.foundation] = "UPDATE_COMPLETE"
    sets: list[str] = []
    original = world.cfn.set_stack_policy

    def refuse_first(**kwargs: Any) -> dict[str, Any]:
        sets.append(kwargs["StackPolicyBody"])
        if len(sets) == 1:
            raise client_error("ValidationError", "Policy rejected", "SetStackPolicy")
        return original(**kwargs)

    world.cfn.set_stack_policy = refuse_first  # type: ignore[method-assign]
    with pytest.raises(ScriptError, match="cannot set the stack policy of DataStack: ValidationError: Policy rejected"):
        rehearse(world, aws_tree)
    assert json.loads(sets[-1]) == json.loads(cfn_deploy.ALLOW_ALL_POLICY)


def test_the_rehearsal_needs_dev_and_an_existing_foundation(world: World, aws_tree: Path) -> None:
    with pytest.raises(ScriptError, match="only runs on dev"):
        cfn_deploy.check_nested_policy("prod", factory=world.factory, emit=Output(), aws_root=aws_tree)
    with pytest.raises(ScriptError, match="deploy dev first"):
        rehearse(world, aws_tree)


# -- masking and the entry point ----------------------------------------------------------------


def test_no_line_shows_an_identifier_and_every_value_is_masked_first(world: World, aws_tree: Path) -> None:
    out = Output()
    result = run_deploy(world, aws_tree, out)
    shown = [line for line in out.lines + result.summary if not line.startswith("::add-mask::")]
    text = "\n".join(shown)
    for secret in (BUCKET, EMAIL, POOL, CLIENT, *fake_outputs().values()):
        if secret != "none":
            assert secret not in text, secret
    masked = {line.removeprefix("::add-mask::") for line in out.lines if line.startswith("::add-mask::")}
    assert {BUCKET, EMAIL, POOL, CLIENT} <= masked


def run_main(world: World, aws_tree: Path, argv: list[str], variables: dict[str, str] | None = None) -> int:
    return cfn_deploy.main(
        argv,
        environ=variables if variables is not None else environ(),
        factory=world.factory,
        guard=world.guard,
        packager=world.packager,
        verifier=world.verifier,
        sleep=world.sleep,
        aws_root=aws_tree,
    )


def test_main_runs_a_review_and_writes_the_summary_file(
    world: World, aws_tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    world.cfn.status[world.foundation] = "UPDATE_COMPLETE"
    monkeypatch.setattr(bundle, "build", lambda *a, **k: world.bundle_step())
    code = run_main(
        world, aws_tree, ["deploy", "--env", "dev", "--review-only"], environ(GITHUB_STEP_SUMMARY=str(summary))
    )
    assert code == 0
    text = summary.read_text(encoding="utf-8")
    assert "foundation: Add DataStack" in text and BUCKET not in text


def test_main_runs_the_rehearsal(world: World, aws_tree: Path) -> None:
    world.cfn.status[world.foundation] = "UPDATE_COMPLETE"
    assert run_main(world, aws_tree, ["check-nested-policy", "--env", "dev"]) == 0


def test_main_reports_a_refusal_without_a_traceback_and_an_unexpected_error_without_its_message(
    world: World, aws_tree: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run_main(world, aws_tree, ["deploy", "--env", "prod", "--evidence"]) == 1
    assert "refused: mode evidence is only available for dev" in capsys.readouterr().err

    def boom(*args: Any, **kwargs: Any) -> None:
        raise EndpointConnectionError(endpoint_url=f"https://{BUCKET}.example")

    monkeypatch.setattr(cfn_deploy, "deploy", boom)
    assert run_main(world, aws_tree, ["deploy", "--env", "dev"]) == 1
    err = capsys.readouterr().err
    assert "unexpected EndpointConnectionError" in err and BUCKET not in err


def test_the_default_bundle_step_publishes_for_a_deploy_and_only_builds_for_a_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(bundle, "publish", lambda *a, **k: calls.append("publish"))
    monkeypatch.setattr(bundle, "build", lambda *a, **k: calls.append("build"))
    common: dict[str, Any] = {
        "environ": {},
        "factory": FakeFactory(),
        "runner": FakeRunner(),
        "masker": Masker(Output()),
        "emit": Output(),
        "aws_root": tmp_path,
    }
    cfn_deploy._default_bundle_step("dev", "deploy", **common)()
    cfn_deploy._default_bundle_step("dev", "review-only", **common)()
    assert calls == ["publish", "build"]
