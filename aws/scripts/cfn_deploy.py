#!/usr/bin/env python3
"""Two-root deploy of one environment through reviewed change sets (spec 004 R2, R6, R7, R15; ADR 0008).

`deploy --env <env>` runs, in this order (mode `deploy`):

1. refusals before any call that changes something: the dev night window (21:50-22:10 America/Panama) and, in
   prod, the missing dev rehearsal of the nested stack policies (`PROD_NESTED_POLICY_REHEARSAL` is not `passed`);
2. the instance bundle is built and uploaded (`bundle.publish`);
3. dev only: when the foundation stack exists, the NAT gateway is switched on (the switch function is invoked);
4. foundation change set (`IncludeNestedStacks`), integrity check of the nested templates, change set guard
   (`cfn_guard`) and execution; an empty change set is skipped;
5. read of the foundation outputs, masked before any other use; prod only: the stack policies of the registry
   (`prodStackPolicies`) are set on the root and on the nested stacks it lists, each one read back; then, in both
   environments, every rule of the VPC default security group is removed and the group is tagged (VPC-02);
6. dev only: NAT on again (idempotent; the first create of the network turns it on by itself);
7. app change set with the outputs as typed parameters (always created: an unchanged app yields an empty change
   set, a changed output or bundle yields changes), guard, execution.

The status of each root is read first and follows the table of ADR 0008: no stack or an empty
`REVIEW_IN_PROGRESS` shell -> create; a `*_COMPLETE` status that holds resources -> update; `ROLLBACK_COMPLETE` ->
delete the stack and create it again; `*_IN_PROGRESS` and `*_FAILED` -> stop, nothing is deleted.

`--review-only` (dev, prod) and `--evidence` (dev only) stop after the change sets: each one is created, checked and
deleted; nothing is executed, no bundle is uploaded, no NAT step runs. If the foundation stack does not exist yet
the app change set cannot be built, and the run says so. `--evidence` adds one count line per root.

`check-nested-policy --env dev` sets the prod stack policies on the dev nested stacks, reads them back and
restores allow-all, so dev stays destroyable.

Nothing prints an identifier: summaries list the action, logical id, type and replacement of each change;
values that hold an id are masked before any line can show them; nothing is written to `GITHUB_OUTPUT`.

Exit codes: 0 done; 1 refused or failed (the message names the cause, never a value).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError

import bundle
import cfn_guard
import cfn_package
from cfn_params import Assembly, RunValues, assemble
from iac_common import (
    AWS_ROOT,
    ROOTS,
    ClientFactory,
    Emit,
    Runner,
    ScriptError,
    Sleep,
    append_lines,
    aws_error,
    default_runner,
    environment_entry,
    error_code,
    in_night_window,
    make_client_factory,
    print_line,
    read_registry,
    redact,
    require_environment,
    root_stack_name,
)
from mask import Masker

CAPABILITIES = ["CAPABILITY_IAM", "CAPABILITY_NAMED_IAM", "CAPABILITY_AUTO_EXPAND"]
OK_TO_DEPLOY = frozenset({"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE", "IMPORT_COMPLETE"})
EMPTY_CHANGE_SET_REASONS = ("didn't contain changes", "No updates are to be performed")
MODES = ("deploy", "review-only", "evidence")
POLL_SECONDS = 15
MAX_POLLS = 240  # 60 minutes, the timeout of the deploy job
REASON_LIMIT = 300
SETTLE_SECONDS = 10
SETTLE_MAX_POLLS = 60
ROOT_POLICY_KEY = "root"
STACK_TYPE = "AWS::CloudFormation::Stack"
ALLOW_ALL_POLICY = json.dumps(
    {"Statement": [{"Effect": "Allow", "Action": "Update:*", "Principal": "*", "Resource": "*"}]}
)
REHEARSAL_VARIABLE = "PROD_NESTED_POLICY_REHEARSAL"
REHEARSAL_PASSED = "passed"
NO_SWITCH = "none"
SWITCH_OUTPUT = "SwitchFunctionName"

Packager = Callable[..., cfn_package.PackageResult]
Verifier = Callable[..., None]
BundleStep = Callable[[], bundle.Bundle]
Clock = Callable[[], datetime]


class ChangeSetGuard(Protocol):
    """Refuses a root change set that holds a forbidden change, nested stacks included.

    An implementation deletes the change set before it raises `ScriptError` that names the logical ids.
    """

    def __call__(self, cfn: Any, *, stack_name: str, change_set_name: str) -> None: ...


class GuardRefusalError(ScriptError):
    """The real guard refused; it has already deleted the change set (and the empty root)."""


@dataclass
class DeployResult:
    """What the workflow summary needs: lines without identifiers and what ran."""

    summary: list[str] = field(default_factory=list)
    executed: dict[str, bool] = field(default_factory=dict)
    stopped_after: str = ""


@dataclass(frozen=True)
class _Root:
    """One root stack of one environment."""

    env: str
    kind: str
    stack_name: str
    region: str


def _root(registry: Mapping[str, Any], env: str, kind: str) -> _Root:
    entry = environment_entry(registry, env)
    return _Root(env, kind, root_stack_name(entry, kind), str(entry["region"]))


def _now() -> datetime:
    return datetime.now(UTC)


def _message(exc: ClientError | BotoCoreError, masker: Masker) -> str:
    """The AWS error code and message, scrubbed of masked values, ARNs, S3 URLs and account ids, and shortened."""
    if isinstance(exc, ClientError):
        text = str(exc.response.get("Error", {}).get("Message", ""))
        return f"{aws_error(exc)}: {redact(masker.scrub(text))[:REASON_LIMIT]}"
    return aws_error(exc)


# --------------------------------------------------------------------------------------------------
# Refusals before the first change
# --------------------------------------------------------------------------------------------------


def check_night_window(env: str, now: Clock = _now) -> None:
    """Refuse a dev deploy that would meet the 22:00 NAT switch-off (ADR 0007)."""
    if env == "dev" and in_night_window(now()):
        raise ScriptError("dev deploys do not start between 21:50 and 22:10 America/Panama: retry after 22:10")


def check_rehearsal_gate(env: str, environ: Mapping[str, str]) -> None:
    """Prod starts only after the dev rehearsal of the nested stack policies (R15)."""
    if env == "prod" and environ.get(REHEARSAL_VARIABLE, "").strip() != REHEARSAL_PASSED:
        raise ScriptError(
            f"prod deploy refused: run 'check-nested-policy --env dev' and set {REHEARSAL_VARIABLE} to "
            f"{REHEARSAL_PASSED}"
        )


# --------------------------------------------------------------------------------------------------
# Stack status and change sets
# --------------------------------------------------------------------------------------------------


def _stack_state(cfn: Any, name: str) -> tuple[str, str] | None:
    """Status and last update time of a stack (what an execution changes), or None when it does not exist."""
    try:
        stack = cfn.describe_stacks(StackName=name)["Stacks"][0]
        return str(stack["StackStatus"]), str(stack.get("LastUpdatedTime", ""))
    except ClientError as exc:
        if error_code(exc) == "ValidationError" and "does not exist" in str(exc):
            return None
        raise ScriptError(f"cannot read the stack status: {aws_error(exc)}") from exc
    except BotoCoreError as exc:
        raise ScriptError(f"cannot read the stack status: {aws_error(exc)}") from exc


def stack_status(cfn: Any, name: str) -> str | None:
    """The status of a stack, or None when it does not exist."""
    state = _stack_state(cfn, name)
    return None if state is None else state[0]


def wait_stack(cfn: Any, name: str, sleep: Sleep, accepted: frozenset[str]) -> str | None:
    """Poll until the stack leaves *_IN_PROGRESS; return the status, or None when it is gone."""
    for _ in range(MAX_POLLS):
        status = stack_status(cfn, name)
        if status is None or not status.endswith("_IN_PROGRESS"):
            if status is not None and status not in accepted:
                raise ScriptError(f"the stack ended in {status}")
            return status
        sleep(POLL_SECONDS)
    raise ScriptError("timed out waiting for the stack")


def _wait_execution_started(
    cfn: Any, stack_name: str, change_set_name: str, before: tuple[str, str] | None, sleep: Sleep
) -> None:
    """Wait until the execution shows on the stack, so an old terminal status is never read as the result.

    Both must hold: the change set left AVAILABLE (CloudFormation removes an executed one, so ChangeSetNotFound
    counts) and the stack status or last update time differs from `before`, read right before the execution.
    """
    for _ in range(MAX_POLLS):
        try:
            page = cfn.describe_change_set(StackName=stack_name, ChangeSetName=change_set_name)
            left = page.get("ExecutionStatus") != "AVAILABLE"
        except (ClientError, BotoCoreError) as exc:
            if aws_error(exc) != "ChangeSetNotFound":
                raise ScriptError(f"cannot read the change set: {aws_error(exc)}") from exc
            left = True
        if left and _stack_state(cfn, stack_name) != before:
            return
        sleep(POLL_SECONDS)
    raise ScriptError("timed out waiting for the change set to start executing")


def _change_set_name(environ: Mapping[str, str], kind: str) -> str:
    run_id = environ.get("GITHUB_RUN_ID", "").strip() or f"local-{uuid.uuid4().hex[:8]}"
    attempt = environ.get("GITHUB_RUN_ATTEMPT", "").strip() or "1"
    return re.sub(r"[^A-Za-z0-9-]", "-", f"deploy-{kind}-{run_id}-{attempt}")[:128]


def _prepare_stack(cfn: Any, root: _Root, sleep: Sleep, emit: Emit, review: bool) -> str:
    """The change set type for the current status (the status table of ADR 0008)."""
    status = stack_status(cfn, root.stack_name)
    if status is None or status == "REVIEW_IN_PROGRESS":
        return "CREATE"
    if status in OK_TO_DEPLOY:
        return "UPDATE"
    if status == "ROLLBACK_COMPLETE":
        if review:
            raise ScriptError(
                f"the {root.kind} stack is in ROLLBACK_COMPLETE; a review deletes nothing: run the deploy"
            )
        emit(f"{root.kind}: ROLLBACK_COMPLETE, deleting the stack to create it again")
        try:
            cfn.delete_stack(StackName=root.stack_name)
        except (ClientError, BotoCoreError) as exc:
            raise ScriptError(f"cannot delete the stack: {aws_error(exc)}") from exc
        wait_stack(cfn, root.stack_name, sleep, frozenset({"DELETE_COMPLETE"}))
        return "CREATE"
    raise ScriptError(f"the {root.kind} stack is in {status}: investigate it (read-only) before deploying again")


def _all_changes(cfn: Any, stack_name: str | None, change_set_name: str) -> tuple[str, str, list[dict[str, Any]]]:
    """Status, reason and every change of a change set (all pages).

    The nested changes come from following the `ChangeSetId` of each nested stack change; that id is an
    ARN, so a nested call passes no stack name.
    """
    changes: list[dict[str, Any]] = []
    token: str | None = None
    while True:
        arguments: dict[str, Any] = {"ChangeSetName": change_set_name}
        if stack_name:
            arguments["StackName"] = stack_name
        if token:
            arguments["NextToken"] = token
        page = cfn.describe_change_set(**arguments)
        changes.extend(page.get("Changes", []))
        token = page.get("NextToken")
        if not token:
            return str(page.get("Status", "")), str(page.get("StatusReason", "")), changes


def _wait_change_set(
    cfn: Any, stack_name: str, change_set_name: str, sleep: Sleep, hidden: tuple[str, ...] = ()
) -> bool:
    """Wait for the change set; False means it holds no changes. `hidden` values never reach the message."""
    for _ in range(MAX_POLLS):
        try:
            status, reason, _ = _all_changes(cfn, stack_name, change_set_name)
        except (ClientError, BotoCoreError) as exc:
            raise ScriptError(f"cannot read the change set: {aws_error(exc)}") from exc
        if status == "CREATE_COMPLETE":
            return True
        if status == "FAILED":
            if any(text in reason for text in EMPTY_CHANGE_SET_REASONS):
                return False
            raise ScriptError(f"change set failed: {redact(reason, hidden)[:REASON_LIMIT]}")
        sleep(POLL_SECONDS)
    raise ScriptError("timed out waiting for the change set")


def _describe(change: Mapping[str, Any]) -> str:
    detail = change.get("ResourceChange", {})
    return (
        f"{detail.get('Action', '-')} {detail.get('LogicalResourceId', '-')} {detail.get('ResourceType', '-')}"
        f" replacement={detail.get('Replacement', '-')}"
    )


def change_summary(cfn: Any, stack_name: str, change_set_name: str) -> tuple[list[str], Counter[str]]:
    """One line per change (action, logical id, type, replacement), nested stacks included, and the action counts."""
    lines: list[str] = []
    counts: Counter[str] = Counter()
    _, _, changes = _all_changes(cfn, stack_name, change_set_name)
    for change in changes:
        lines.append(_describe(change))
        detail = change.get("ResourceChange", {})
        counts[str(detail.get("Action", "-"))] += 1
        if detail.get("ChangeSetId"):
            _, _, nested = _all_changes(cfn, None, str(detail["ChangeSetId"]))
            lines.extend(f"{detail.get('LogicalResourceId')}: {_describe(item)}" for item in nested)
            counts.update(str(item.get("ResourceChange", {}).get("Action", "-")) for item in nested)
    return lines, counts


def _discard(cfn: Any, stack_name: str, change_set_name: str, kind: str) -> None:
    """Delete the change set and, after a first create, the empty stack it leaves behind."""
    try:
        cfn.delete_change_set(StackName=stack_name, ChangeSetName=change_set_name)
    except (ClientError, BotoCoreError) as exc:
        if aws_error(exc) != "ChangeSetNotFound":  # already deleted by the step that refused it
            raise ScriptError(f"cannot delete the change set: {aws_error(exc)}") from exc
    if kind == "CREATE":
        _delete_review_shell(cfn, stack_name)


def _discard_quietly(cfn: Any, stack_name: str, change_set_name: str, kind: str) -> None:
    """Best-effort cleanup of a review that failed; the original error is the one to report."""
    try:
        _discard(cfn, stack_name, change_set_name, kind)
    except ScriptError as exc:
        print(f"cleanup after the refusal failed: {exc}", file=sys.stderr)


def _delete_review_shell(cfn: Any, stack_name: str) -> None:
    """Delete the stack only when it is the empty REVIEW_IN_PROGRESS shell a first create leaves."""
    try:
        if stack_status(cfn, stack_name) == "REVIEW_IN_PROGRESS":
            cfn.delete_stack(StackName=stack_name)
    except (ClientError, BotoCoreError) as exc:
        raise ScriptError(f"cannot delete the empty stack: {aws_error(exc)}") from exc


def make_guard(sleep: Sleep = time.sleep) -> ChangeSetGuard:
    """The change set guard of `cfn_guard`, as a `ChangeSetGuard`; a refusal also removes the empty root."""

    def guard(cfn: Any, *, stack_name: str, change_set_name: str) -> None:
        try:
            cfn_guard.check_root_change_set(cfn, stack_name, change_set_name, sleep)
        except cfn_guard.GuardRefusedError as exc:
            _delete_review_shell(cfn, stack_name)
            raise GuardRefusalError(
                "the change set guard refused the stack and the change set was deleted: "
                + "; ".join(redact(violation) for violation in exc.violations)
            ) from exc

    return guard


@dataclass(frozen=True)
class _Services:
    """What every root step needs, bundled so the steps keep short signatures."""

    factory: ClientFactory
    runner: Runner
    emit: Emit
    sleep: Sleep
    masker: Masker
    guard: ChangeSetGuard
    packager: Packager
    verifier: Verifier
    environ: Mapping[str, str]
    aws_root: Path


def _review_and_execute(
    cfn: Any,
    root: _Root,
    name: str,
    kind: str,
    *,
    packaged_template: Path,
    s3: Any,
    services: _Services,
    summary: list[str],
    review: bool,
    bucket: str,
) -> tuple[bool, Counter[str]]:
    """Wait for the change set, check it and execute it; False when nothing was executed.

    A review stops after the guard: the change set (and an empty first-create root) is deleted.
    """
    emit, sleep = services.emit, services.sleep
    counts: Counter[str] = Counter()
    try:
        ready = _wait_change_set(cfn, root.stack_name, name, sleep, (bucket,) if bucket else ())
        lines, counts = change_summary(cfn, root.stack_name, name) if ready else ([], counts)
    except (ClientError, BotoCoreError) as exc:
        _discard_quietly(cfn, root.stack_name, name, kind)
        raise ScriptError(f"cannot read the change set: {aws_error(exc)}") from exc
    except ScriptError:
        _discard_quietly(cfn, root.stack_name, name, kind)
        raise
    if not ready:
        _discard(cfn, root.stack_name, name, kind)
        summary.append(f"{root.kind}: no changes")
        emit(summary[-1])
        return False, counts
    for line in lines:
        emit(line)
    summary.extend(f"{root.kind}: {line}" for line in lines)
    try:
        # The guard waits for every nested change set, so the integrity check reads them only when ready.
        services.guard(cfn, stack_name=root.stack_name, change_set_name=name)
        services.verifier(
            cfn,
            s3,
            stack_name=root.stack_name,
            change_set_name=name,
            packaged_template=packaged_template,
            change_set_type=kind,
            bucket=bucket or None,
        )
    except GuardRefusalError:
        raise
    except ScriptError:
        _discard_quietly(cfn, root.stack_name, name, kind)
        raise
    if review:
        _discard(cfn, root.stack_name, name, kind)
        summary.append(f"{root.kind}: review only, change set deleted, nothing executed")
        emit(summary[-1])
        return False, counts
    before = _stack_state(cfn, root.stack_name)
    try:
        cfn.execute_change_set(StackName=root.stack_name, ChangeSetName=name)
    except (ClientError, BotoCoreError) as exc:
        raise ScriptError(f"cannot execute the change set: {aws_error(exc)}") from exc
    _wait_execution_started(cfn, root.stack_name, name, before, sleep)
    final = wait_stack(
        cfn, root.stack_name, sleep, frozenset({"CREATE_COMPLETE" if kind == "CREATE" else "UPDATE_COMPLETE"})
    )
    if final is None:
        raise ScriptError(f"the {root.kind} stack is gone after the change set was executed")
    emit(f"{root.kind}: {kind.lower()} complete")
    summary.append(f"{root.kind}: {kind.lower()} complete")
    return True, counts


def _run_root(
    root: _Root,
    assemble_with: Callable[[str], Assembly],
    services: _Services,
    summary: list[str],
    *,
    review: bool,
) -> tuple[bool, Counter[str]]:
    """Package one root, assemble its parameters, create its change set, check it and execute it (or review it).

    `assemble_with` receives the artifacts bucket name that the packaging read, and returns the parameters.
    """
    cfn = services.factory("cloudformation", root.region)
    packaged = services.packager(
        root.env,
        root.kind,
        environ=services.environ,
        factory=services.factory,
        runner=services.runner,
        masker=services.masker,
        aws_root=services.aws_root,
    )
    assembly = assemble_with(packaged.bucket)
    summary.extend(assembly.summary)
    kind = _prepare_stack(cfn, root, services.sleep, services.emit, review)
    name = _change_set_name(services.environ, root.kind)
    try:
        cfn.create_change_set(
            StackName=root.stack_name,
            ChangeSetName=name,
            ChangeSetType=kind,
            TemplateBody=packaged.packaged_template.read_text(encoding="utf-8"),
            Parameters=[{"ParameterKey": k, "ParameterValue": v} for k, v in assembly.parameters.items()],
            Tags=[{"Key": k, "Value": v} for k, v in assembly.tags.items()],
            Capabilities=CAPABILITIES,
            IncludeNestedStacks=True,
        )
    except (ClientError, BotoCoreError, OSError) as exc:
        label = aws_error(exc) if isinstance(exc, ClientError | BotoCoreError) else type(exc).__name__
        raise ScriptError(f"cannot create the {root.kind} change set: {label}") from exc
    return _review_and_execute(
        cfn,
        root,
        name,
        kind,
        packaged_template=packaged.packaged_template,
        s3=services.factory("s3", root.region),
        services=services,
        summary=summary,
        review=review,
        bucket=packaged.bucket,
    )


# --------------------------------------------------------------------------------------------------
# Foundation outputs and the NAT switch
# --------------------------------------------------------------------------------------------------


def read_outputs(cfn: Any, root: _Root, expected: Sequence[str], masker: Masker) -> dict[str, str]:
    """The outputs of a root stack, masked before they are returned; a missing expected output fails."""
    try:
        stack = cfn.describe_stacks(StackName=root.stack_name)["Stacks"][0]
        values = {str(item["OutputKey"]): str(item["OutputValue"]) for item in stack.get("Outputs", [])}
    except (ClientError, BotoCoreError, KeyError, IndexError) as exc:
        label = aws_error(exc) if isinstance(exc, ClientError | BotoCoreError) else type(exc).__name__
        raise ScriptError(f"cannot read the {root.kind} stack outputs: {label}") from exc
    masker.mask_outputs(values)
    missing = [key for key in expected if not values.get(key)]
    if missing:
        raise ScriptError(f"the {root.kind} stack lacks the outputs: {', '.join(missing)}")
    return values


def lock_default_security_group(ec2: Any, vpc_id: str, name: str, tags: Mapping[str, str]) -> str:
    """Remove every rule of the VPC default security group and tag it (control VPC-02). Idempotent."""
    wanted = [{"Name": "vpc-id", "Values": [vpc_id]}, {"Name": "group-name", "Values": ["default"]}]
    try:
        groups = ec2.describe_security_groups(Filters=wanted).get("SecurityGroups", [])
        if len(groups) != 1 or groups[0].get("GroupName") != "default" or groups[0].get("VpcId") != vpc_id:
            raise ScriptError("cannot lock the default security group: exactly one is expected in the VPC")
        group_id = groups[0]["GroupId"]
        rules: list[dict[str, Any]] = []
        arguments: dict[str, Any] = {"Filters": [{"Name": "group-id", "Values": [group_id]}]}
        while True:
            page = ec2.describe_security_group_rules(**arguments)
            rules.extend(page.get("SecurityGroupRules", []))
            if not page.get("NextToken"):
                break
            arguments["NextToken"] = page["NextToken"]
        ingress = [rule["SecurityGroupRuleId"] for rule in rules if not rule["IsEgress"]]
        egress = [rule["SecurityGroupRuleId"] for rule in rules if rule["IsEgress"]]
        if ingress:
            ec2.revoke_security_group_ingress(GroupId=group_id, SecurityGroupRuleIds=ingress)
        if egress:
            ec2.revoke_security_group_egress(GroupId=group_id, SecurityGroupRuleIds=egress)
        labels = [{"Key": key, "Value": value} for key, value in {"Name": name, **tags}.items()]
        ec2.create_tags(Resources=[group_id], Tags=labels)
    except (ClientError, BotoCoreError, KeyError) as exc:
        label = aws_error(exc) if isinstance(exc, ClientError | BotoCoreError) else "KeyError"
        raise ScriptError(f"cannot lock the default security group: {label}") from exc
    return f"default security group locked: {len(ingress)} ingress and {len(egress)} egress rules removed"


def nat_on(lambda_client: Any, env: str, outputs: Mapping[str, str], emit: Emit) -> bool:
    """Invoke the NAT switch with action `on` (dev only; prod has no switch). True when it ran.

    The function waits inside the invocation until the gateway is available and the private route exists, and
    answers with its outcome; any outcome other than `on` (for example `refused` while the network is being
    deleted) stops the deploy.
    """
    function = outputs.get(SWITCH_OUTPUT, NO_SWITCH)
    if env != "dev" or function in ("", NO_SWITCH):
        return False
    try:
        response = lambda_client.invoke(
            FunctionName=function,
            InvocationType="RequestResponse",
            Payload=json.dumps({"action": "on"}).encode("utf-8"),
        )
    except (ClientError, BotoCoreError) as exc:
        raise ScriptError(f"cannot invoke the NAT switch: {aws_error(exc)}") from exc
    if response.get("FunctionError"):
        raise ScriptError(f"the NAT switch returned an error ({response['FunctionError']})")
    try:
        outcome = str(json.loads(response["Payload"].read())["outcome"])
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ScriptError(f"the NAT switch answered without an outcome ({type(exc).__name__})") from exc
    if outcome != "on":
        raise ScriptError(f"the NAT switch did not turn the gateway on (outcome {outcome})")
    emit("NAT switch invoked with action 'on': gateway available and private route present")
    return True


def _nat_before_foundation(root: _Root, services: _Services) -> None:
    """Dev: when the foundation exists, the NAT is on before its change set is created (ADR 0008)."""
    cfn = services.factory("cloudformation", root.region)
    if root.env != "dev" or stack_status(cfn, root.stack_name) not in OK_TO_DEPLOY:
        return
    outputs = read_outputs(cfn, root, (SWITCH_OUTPUT,), services.masker)
    nat_on(services.factory("lambda", root.region), root.env, outputs, services.emit)


# --------------------------------------------------------------------------------------------------
# Stack policies (prod) and their dev rehearsal
# --------------------------------------------------------------------------------------------------


def _policy_map(registry: Mapping[str, Any], kind: str) -> dict[str, str]:
    """Logical id (`root` or a nested stack) -> policy file name of one root; empty when the root has none.

    The foundation must have one: R15 protects the data stack.
    """
    mapping = (registry.get("prodStackPolicies") or {}).get(kind)
    if mapping is None and kind != "foundation":
        return {}
    if not isinstance(mapping, dict) or not isinstance(mapping.get(ROOT_POLICY_KEY), str):
        raise ScriptError(f"the stack registry lacks prodStackPolicies for {kind}")
    return {str(key): str(value) for key, value in mapping.items()}


def _read_policy(aws_root: Path, file_name: str) -> str:
    try:
        return (aws_root / "cloudformation" / "templates" / file_name).read_text(encoding="utf-8")
    except OSError as exc:
        raise ScriptError(f"cannot read the stack policy file: {type(exc).__name__}") from exc


def _same_json(left: str, right: str, label: str) -> bool:
    try:
        return bool(json.loads(left) == json.loads(right))
    except ValueError as exc:
        raise ScriptError(f"the stack policy of {label} is not valid JSON") from exc


def _settle(cfn: Any, stack: str, label: str, sleep: Sleep) -> None:
    """Wait until a stack is no longer *_IN_PROGRESS: a stack that still cleans up refuses SetStackPolicy."""
    for _ in range(SETTLE_MAX_POLLS):
        status = stack_status(cfn, stack)
        if status is None:
            raise ScriptError(f"the stack of {label} does not exist")
        if not status.endswith("_IN_PROGRESS"):
            return
        sleep(SETTLE_SECONDS)
    raise ScriptError(f"timed out waiting for the stack of {label} to settle")


def _apply_policy(cfn: Any, stack: str, policy: str, label: str, masker: Masker, sleep: Sleep) -> None:
    """SetStackPolicy, then GetStackPolicy and compare; `label` (never the stack id) names the stack.

    The AWS error code and message are part of the failure (scrubbed), so a refusal is never a bare "failed".
    """
    _settle(cfn, stack, label, sleep)
    try:
        cfn.set_stack_policy(StackName=stack, StackPolicyBody=policy)
        applied = cfn.get_stack_policy(StackName=stack).get("StackPolicyBody", "")
    except (ClientError, BotoCoreError) as exc:
        raise ScriptError(f"cannot set the stack policy of {label}: {_message(exc, masker)}") from exc
    if not applied or not _same_json(applied, policy, label):
        raise ScriptError(f"the stack policy of {label} read back differs from the versioned one")


def _nested_stack_ids(cfn: Any, root: str, logical_ids: Sequence[str], masker: Masker) -> dict[str, str]:
    """Physical stack ids of the nested stacks, by logical id, masked; a missing one fails."""
    found: dict[str, str] = {}
    token: str | None = None
    try:
        while True:
            page = cfn.list_stack_resources(StackName=root, **({"NextToken": token} if token else {}))
            for item in page.get("StackResourceSummaries", []):
                if item.get("ResourceType") == STACK_TYPE and item.get("LogicalResourceId") in logical_ids:
                    found[str(item["LogicalResourceId"])] = str(item["PhysicalResourceId"])
            token = page.get("NextToken")
            if not token:
                break
    except (ClientError, BotoCoreError) as exc:
        raise ScriptError(f"cannot list the nested stacks: {aws_error(exc)}") from exc
    for value in found.values():
        masker.mask(value, always=True)
    missing = [logical for logical in logical_ids if logical not in found]
    if missing:
        raise ScriptError(f"nested stack not found in the root stack: {', '.join(missing)}")
    return found


def harden_prod(
    cfn: Any, root: _Root, registry: Mapping[str, Any], aws_root: Path, masker: Masker, sleep: Sleep
) -> list[str]:
    """The stack policy of one prod root and of its nested stacks, each read back; no termination protection."""
    files = _policy_map(registry, root.kind)
    if not files:
        return []
    policies = {logical: _read_policy(aws_root, name) for logical, name in files.items()}
    _apply_policy(cfn, root.stack_name, policies[ROOT_POLICY_KEY], f"the {root.kind} root stack", masker, sleep)
    nested = [logical for logical in files if logical != ROOT_POLICY_KEY]
    ids = _nested_stack_ids(cfn, root.stack_name, nested, masker)
    for logical in nested:
        _apply_policy(cfn, ids[logical], policies[logical], logical, masker, sleep)
    return [f"{root.kind}: stack policy attached to the root and {', '.join(nested) or 'no nested stack'}"]


def check_nested_policy(
    env: str,
    *,
    factory: ClientFactory,
    emit: Emit,
    sleep: Sleep = time.sleep,
    masker: Masker | None = None,
    aws_root: Path = AWS_ROOT,
) -> list[str]:
    """Dev rehearsal of the prod nested policies: set them, read them back, restore allow-all.

    The only write is SetStackPolicy on the dev nested stacks; allow-all is restored even when a policy is
    refused or differs, so dev stays destroyable.
    """
    if env != "dev":
        raise ScriptError("the nested policy rehearsal only runs on dev")
    hide = masker or Masker(emit)
    registry = read_registry(aws_root)
    region = str(environment_entry(registry, env)["region"])
    cfn = factory("cloudformation", region)
    targets: list[tuple[str, str, str]] = []  # (label, stack id, policy)
    for kind in ROOTS:
        files = _policy_map(registry, kind)
        nested = [logical for logical in files if logical != ROOT_POLICY_KEY]
        if not nested:
            continue
        root = _root(registry, env, kind)
        if stack_status(cfn, root.stack_name) is None:
            raise ScriptError(f"the {kind} stack not found: deploy dev first")
        ids = _nested_stack_ids(cfn, root.stack_name, nested, hide)
        targets += [(logical, ids[logical], _read_policy(aws_root, files[logical])) for logical in nested]
    lines: list[str] = []
    failure: ScriptError | None = None
    for label, stack_id, policy in targets:
        try:
            _apply_policy(cfn, stack_id, policy, label, hide, sleep)
            lines.append(f"{label}: prod policy set and read back")
        except ScriptError as exc:
            failure = failure or exc
    for label, stack_id, _ in targets:
        try:
            _apply_policy(cfn, stack_id, ALLOW_ALL_POLICY, label, hide, sleep)
            lines.append(f"{label}: allow-all restored")
        except ScriptError as exc:
            failure = failure or exc
    if failure:
        raise failure
    for line in lines:
        emit(line)
    return lines


# --------------------------------------------------------------------------------------------------
# The deploy
# --------------------------------------------------------------------------------------------------


def _evidence_line(kind: str, counts: Counter[str]) -> str:
    detail = ", ".join(f"{action}={counts[action]}" for action in sorted(counts)) or "no changes"
    return f"evidence {kind}: {detail}; guard and nested template integrity passed"


def _foundation_assembly(env: str, services: _Services) -> Callable[[str], Assembly]:
    def make(bucket: str) -> Assembly:
        return assemble(
            env,
            "foundation",
            environ=services.environ,
            factory=services.factory,
            masker=services.masker,
            values=RunValues(artifacts_bucket=bucket),
            aws_root=services.aws_root,
        )

    return make


def _app_assembly(
    env: str, services: _Services, outputs: Mapping[str, str], built: bundle.Bundle
) -> Callable[[str], Assembly]:
    def make(bucket: str) -> Assembly:
        return assemble(
            env,
            "app",
            environ=services.environ,
            factory=services.factory,
            masker=services.masker,
            values=RunValues(bucket, built.key, built.sha256),
            outputs=outputs,
            aws_root=services.aws_root,
        )

    return make


def _app_review(
    env: str,
    registry: Mapping[str, Any],
    services: _Services,
    summary: list[str],
    bundle_step: BundleStep,
    *,
    evidence: bool,
) -> None:
    """Review of the app change set from the current foundation outputs, or a statement that it cannot be built."""
    foundation = _root(registry, env, "foundation")
    cfn = services.factory("cloudformation", foundation.region)
    if stack_status(cfn, foundation.stack_name) not in OK_TO_DEPLOY:
        line = "app: the app change set cannot be built yet: the foundation stack does not exist"
        services.emit(line)
        summary.append(line)
        return
    outputs = read_outputs(cfn, foundation, registry["roots"]["foundation"]["outputs"], services.masker)
    make = _app_assembly(env, services, outputs, bundle_step())
    _, counts = _run_root(_root(registry, env, "app"), make, services, summary, review=True)
    if evidence:
        summary.append(_evidence_line("app", counts))


def _default_bundle_step(
    env: str,
    mode: str,
    *,
    environ: Mapping[str, str],
    factory: ClientFactory,
    runner: Runner,
    masker: Masker,
    emit: Emit,
    aws_root: Path,
) -> BundleStep:
    """Deploy builds and uploads the bundle; a review only builds it (nothing is uploaded)."""
    if mode == "deploy":
        return lambda: bundle.publish(
            env, environ=environ, factory=factory, runner=runner, masker=masker, emit=emit, aws_root=aws_root
        )
    return lambda: bundle.build(env, environ=environ, runner=runner, emit=emit, aws_root=aws_root)


def deploy(
    env: str,
    *,
    mode: str = "deploy",
    environ: Mapping[str, str],
    factory: ClientFactory,
    runner: Runner,
    emit: Emit,
    sleep: Sleep,
    guard: ChangeSetGuard,
    packager: Packager = cfn_package.package,
    verifier: Verifier = cfn_package.verify_nested_integrity,
    bundle_step: BundleStep | None = None,
    now: Clock = _now,
    masker: Masker | None = None,
    aws_root: Path = AWS_ROOT,
) -> DeployResult:
    """Deploy one environment (or only review it); raises ScriptError on any refusal."""
    require_environment(env)
    if mode not in MODES:
        raise ScriptError(f"unknown mode '{mode}' (expected one of {', '.join(MODES)})")
    review = mode != "deploy"
    if mode == "evidence" and env != "dev":
        raise ScriptError("mode evidence is only available for dev")
    hide = masker or Masker(emit)
    step = bundle_step or _default_bundle_step(
        env, mode, environ=environ, factory=factory, runner=runner, masker=hide, emit=emit, aws_root=aws_root
    )
    services = _Services(factory, runner, emit, sleep, hide, guard, packager, verifier, environ, aws_root)
    registry = read_registry(aws_root)
    foundation, app = _root(registry, env, "foundation"), _root(registry, env, "app")
    result = DeployResult()
    summary = result.summary

    if review:
        executed, counts = _run_root(foundation, _foundation_assembly(env, services), services, summary, review=True)
        result.executed["foundation"] = executed
        if mode == "evidence":
            summary.append(_evidence_line("foundation", counts))
        _app_review(env, registry, services, summary, step, evidence=mode == "evidence")
        result.stopped_after = "change sets"
        return result

    check_night_window(env, now)
    check_rehearsal_gate(env, environ)
    built = step()
    _nat_before_foundation(foundation, services)
    assemblies: list[Assembly] = []  # kept for the tags and the region code of the default security group
    make_foundation = _foundation_assembly(env, services)

    def keep(bucket: str) -> Assembly:
        assemblies.append(make_foundation(bucket))
        return assemblies[-1]

    result.executed["foundation"], _ = _run_root(foundation, keep, services, summary, review=False)
    cfn = factory("cloudformation", foundation.region)
    if env == "prod":
        hardened = harden_prod(cfn, foundation, registry, aws_root, hide, sleep)
        summary.extend(hardened)
        for line in hardened:
            emit(line)
    outputs = read_outputs(cfn, foundation, registry["roots"]["foundation"]["outputs"], hide)
    name = f"sgp-{assemblies[0].parameters['RegionCode']}-oecalc-instance-default-{env}"
    ec2 = factory("ec2", foundation.region)
    summary.append(lock_default_security_group(ec2, outputs["VpcId"], name, assemblies[0].tags))
    emit(summary[-1])
    if nat_on(factory("lambda", foundation.region), env, outputs, emit):
        summary.append("NAT switch: gateway on before the app change set")
    make = _app_assembly(env, services, outputs, built)
    result.executed["app"], _ = _run_root(app, make, services, summary, review=False)
    return result


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: Runner = default_runner,
    factory: ClientFactory | None = None,
    guard: ChangeSetGuard | None = None,
    packager: Packager = cfn_package.package,
    verifier: Verifier = cfn_package.verify_nested_integrity,
    sleep: Sleep = time.sleep,
    aws_root: Path = AWS_ROOT,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    deploy_parser = commands.add_parser("deploy", help="deploy both root stacks of an environment")
    deploy_parser.add_argument("--env", required=True)
    modes = deploy_parser.add_mutually_exclusive_group()
    modes.add_argument("--review-only", action="store_true", help="create, check and delete the change sets")
    modes.add_argument("--evidence", action="store_true", help="like --review-only, plus count lines (dev only)")
    rehearsal = commands.add_parser(
        "check-nested-policy", help="dev rehearsal of the prod nested stack policies (restores allow-all)"
    )
    rehearsal.add_argument("--env", required=True)
    args = parser.parse_args(argv)
    variables = os.environ if environ is None else environ
    masker = Masker(print_line)
    try:
        if args.command == "check-nested-policy":
            check_nested_policy(
                args.env,
                factory=factory or make_client_factory(),
                emit=print_line,
                sleep=sleep,
                masker=masker,
                aws_root=aws_root,
            )
            return 0
        mode = "review-only" if args.review_only else "evidence" if args.evidence else "deploy"
        result = deploy(
            args.env,
            mode=mode,
            environ=variables,
            factory=factory or make_client_factory(),
            runner=runner,
            emit=print_line,
            sleep=sleep,
            guard=guard or make_guard(sleep),
            packager=packager,
            verifier=verifier,
            masker=masker,
            aws_root=aws_root,
        )
        append_lines(variables.get("GITHUB_STEP_SUMMARY"), [masker.scrub(line) for line in result.summary])
    except ScriptError as exc:
        print(f"refused: {masker.scrub(str(exc))}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        # Safety net: the message and arguments of these errors can hold ARNs, account ids or bucket names.
        print(f"failed: unexpected {type(exc).__name__} in the {args.command} step", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
