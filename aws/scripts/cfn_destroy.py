#!/usr/bin/env python3
"""Destroy of the dev environment, two root stacks, plan by default (spec 004 R10).

`--mode plan` (the default) only reads: it lists each root, its nested stacks and their resources (logical id and
type), the buckets that would be emptied and the NAT gateways that are live. Nothing is changed.

`--mode destroy` runs, in this order:

1. dev, foundation root exists: the NAT switch is invoked with action `off` and the run waits until no NAT gateway
   of the VPC is live (the network stack would also turn it off when it is deleted; doing it first keeps the
   Elastic IP free before the deletion starts);
2. the load balancer and server access log buckets of the app root (outputs of the app root) are emptied, every
   version and delete marker (the buckets are not retained and a bucket with objects cannot be deleted);
3. the app root is deleted and awaited;
4. the foundation root is deleted and awaited; it is refused while the app root still exists.

Nothing in the dev templates is retained: `DeletionPolicy: Retain` is on prod-only resources (the key, the backup
vault), and the dev key is deleted with the stack and left in pending deletion (the post-destroy check labels it).

A root that ends in `DELETE_FAILED` is reported with the nested stack path, the logical id, the type and the AWS
reason of every failed resource, scrubbed of identifiers; the run then fails. A second run continues from there.

Only dev can be destroyed. Identifiers are masked before use and never printed. `IAC_TOOL` is not read.

Exit codes: 0 done; 1 refused or failed (the message names the cause, never a value).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from cfn_deploy import (
    NO_SWITCH,
    REASON_LIMIT,
    STACK_TYPE,
    SWITCH_OUTPUT,
    _Root,
    read_outputs,
    stack_status,
    wait_stack,
)
from iac_common import (
    AWS_ROOT,
    ClientFactory,
    Emit,
    ScriptError,
    Sleep,
    append_lines,
    aws_error,
    environment_entry,
    error_code,
    make_client_factory,
    print_line,
    read_registry,
    redact,
    root_stack_name,
)
from mask import Masker

DESTROYABLE_ENV = "dev"
MODES = ("plan", "destroy")
LIVE_NAT_STATES = ["pending", "available", "deleting"]
NAT_POLL_SECONDS = 10
NAT_MAX_POLLS = 30
BUCKET_OUTPUTS = ("AlbLogsBucketName", "ServerLogsBucketName")
BUCKET_BATCH = 1000
MAX_EMPTY_PASSES = 500
MAX_NESTING = 4
MAX_LISTED = 80
DELETED = frozenset({"DELETE_COMPLETE"})
DELETE_FAILED = "DELETE_FAILED"
FAILED_ACCEPTED = frozenset({*DELETED, DELETE_FAILED})
VPC_OUTPUT = "VpcId"


@dataclass
class DestroyResult:
    """What the workflow summary needs: lines without identifiers and whether anything was changed."""

    summary: list[str] = field(default_factory=list)
    executed: bool = False


@contextmanager
def _aws(action: str) -> Iterator[None]:
    """Turn an AWS failure into a ScriptError that names the action and the error code only."""
    try:
        yield
    except (ClientError, BotoCoreError) as exc:
        raise ScriptError(f"cannot {action}: {aws_error(exc)}") from exc


# --------------------------------------------------------------------------------------------------
# Stack resources: plan listing and DELETE_FAILED report
# --------------------------------------------------------------------------------------------------


def stack_resources(cfn: Any, stack: str) -> list[dict[str, Any]]:
    """Every resource summary of a stack (all pages)."""
    resources: list[dict[str, Any]] = []
    arguments: dict[str, Any] = {"StackName": stack}
    while True:
        page = cfn.list_stack_resources(**arguments)
        resources += page.get("StackResourceSummaries", [])
        token = page.get("NextToken")
        if not token:
            return resources
        arguments["NextToken"] = token


def _walk(cfn: Any, stack: str, path: str, masker: Masker, depth: int = 0) -> Iterator[tuple[str, dict[str, Any], str]]:
    """Yield (path, resource, nested stack id) for every resource, descending into nested stacks."""
    if depth > MAX_NESTING:
        raise ScriptError("the stack nesting is deeper than expected")
    for resource in stack_resources(cfn, stack):
        nested = str(resource.get("PhysicalResourceId", "")) if resource.get("ResourceType") == STACK_TYPE else ""
        masker.mask(nested)
        yield path, resource, nested
        if nested:
            yield from _walk(cfn, nested, f"{path} > {resource['LogicalResourceId']}", masker, depth + 1)


def failed_resources(cfn: Any, stack: str, kind: str, masker: Masker) -> list[str]:
    """Lines for every DELETE_FAILED resource of a root and its nested stacks, without identifiers."""
    lines: list[str] = []
    with _aws("read the resources of the failed stack"):
        for path, resource, _nested in _walk(cfn, stack, f"{kind} root", masker):
            if resource.get("ResourceStatus") != DELETE_FAILED:
                continue
            reason = redact(masker.scrub(str(resource.get("ResourceStatusReason", ""))))[:REASON_LIMIT]
            lines.append(
                f"DELETE_FAILED in {path}: {resource['LogicalResourceId']} ({resource.get('ResourceType', '?')}): "
                f"{reason or 'no reason given'}"
            )
    return lines


def _plan_listing(cfn: Any, stack: str, kind: str, masker: Masker) -> list[str]:
    """One line per nested stack and per resource of a root that exists."""
    lines = [f"{kind} root: exists, would be deleted"]
    shown = 0
    with _aws("read the resources of the stack"):
        for path, resource, nested in _walk(cfn, stack, f"{kind} root", masker):
            if shown == MAX_LISTED:
                lines.append("  ... more resources not listed")
                break
            label = "nested stack" if nested else "resource"
            lines.append(f"  {label}: {path} > {resource['LogicalResourceId']} ({resource.get('ResourceType', '?')})")
            shown += 1
    return lines


# --------------------------------------------------------------------------------------------------
# NAT and buckets
# --------------------------------------------------------------------------------------------------


def live_nat_count(ec2: Any, vpc_id: str) -> int:
    with _aws("read the NAT gateways"):
        gateways = ec2.describe_nat_gateways(
            Filter=[{"Name": "vpc-id", "Values": [vpc_id]}, {"Name": "state", "Values": LIVE_NAT_STATES}]
        )
    return len(gateways.get("NatGateways", []))


def _outcome(response: Mapping[str, Any]) -> str:
    try:
        return str(json.loads(response["Payload"].read())["outcome"])
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ScriptError(f"the NAT switch answered without an outcome ({type(exc).__name__})") from exc


def nat_off(lambda_client: Any, ec2: Any, function: str, vpc_id: str, sleep: Sleep, emit: Emit) -> None:
    """Invoke the switch with `off` and wait until no gateway of the VPC is live."""
    with _aws("invoke the NAT switch"):
        response = lambda_client.invoke(
            FunctionName=function,
            InvocationType="RequestResponse",
            Payload=json.dumps({"action": "off"}).encode("utf-8"),
        )
    if response.get("FunctionError"):
        raise ScriptError(f"the NAT switch returned an error ({response['FunctionError']})")
    outcome = _outcome(response)
    if outcome != "off":
        raise ScriptError(
            f"the NAT switch did not turn the gateway off (outcome {outcome}); a stack operation may be running"
        )
    emit("NAT switch invoked with action 'off'")
    _poll(lambda: live_nat_count(ec2, vpc_id) == 0, sleep, "timed out waiting for the NAT gateway to be deleted")
    emit("NAT gateway deleted")


def _poll(done: Callable[[], bool], sleep: Sleep, failure: str) -> None:
    for _ in range(NAT_MAX_POLLS):
        if done():
            return
        sleep(NAT_POLL_SECONDS)
    raise ScriptError(failure)


def empty_bucket(s3: Any, bucket: str, emit: Emit) -> None:
    """Delete every object version and delete marker of the bucket; a bucket that is gone is fine."""
    removed = 0
    for _ in range(MAX_EMPTY_PASSES):
        try:
            page = s3.list_object_versions(Bucket=bucket, MaxKeys=BUCKET_BATCH)
            items = [
                {"Key": item["Key"], "VersionId": item["VersionId"]}
                for item in (*page.get("Versions", []), *page.get("DeleteMarkers", []))
            ]
            if not items:
                emit(f"log bucket empty ({removed} versions and markers removed)")
                return
            result = s3.delete_objects(Bucket=bucket, Delete={"Objects": items, "Quiet": True})
        except ClientError as exc:
            if error_code(exc) == "NoSuchBucket":
                emit("log bucket does not exist")
                return
            raise ScriptError(f"cannot empty a log bucket: {aws_error(exc)}") from exc
        except BotoCoreError as exc:
            raise ScriptError(f"cannot empty a log bucket: {aws_error(exc)}") from exc
        if result.get("Errors"):
            raise ScriptError(f"{len(result['Errors'])} object versions could not be deleted from a log bucket")
        removed += len(items)
    raise ScriptError("a log bucket still holds objects after the maximum number of passes")


def app_buckets(cfn: Any, root: _Root, masker: Masker) -> list[str]:
    """The log bucket names in the outputs of the app root, masked; empty when the root does not exist."""
    if stack_status(cfn, root.stack_name) is None:
        return []
    outputs = read_outputs(cfn, root, (), masker)
    return [outputs[key] for key in BUCKET_OUTPUTS if outputs.get(key)]


# --------------------------------------------------------------------------------------------------
# Stacks
# --------------------------------------------------------------------------------------------------


def delete_root(cfn: Any, name: str, kind: str, sleep: Sleep, emit: Emit, masker: Masker) -> None:
    """Delete one root stack and wait; a root that does not exist is skipped; DELETE_FAILED is reported."""
    if stack_status(cfn, name) is None:
        emit(f"{kind} root does not exist, nothing to delete")
        return
    with _aws(f"delete the {kind} root"):
        cfn.delete_stack(StackName=name)
    try:
        status = wait_stack(cfn, name, sleep, FAILED_ACCEPTED)
    except ScriptError as exc:
        raise ScriptError(f"the {kind} root was not deleted: {exc}") from exc
    if status == DELETE_FAILED:
        for line in failed_resources(cfn, name, kind, masker) or [
            f"DELETE_FAILED in {kind} root: no failed resource found"
        ]:
            emit(line)
        raise ScriptError(f"the {kind} root ended in DELETE_FAILED; see the lines above, fix the cause and run again")
    emit(f"{kind} root deleted")


def delete_foundation_if_app_gone(
    cfn: Any, *, app_name: str, foundation_name: str, sleep: Sleep, emit: Emit, masker: Masker
) -> None:
    """Refuse to delete the foundation root while the app root exists (the app reads its network and data)."""
    if stack_status(cfn, app_name) is not None:
        raise ScriptError("refusing to delete the foundation root: the app root still exists")
    delete_root(cfn, foundation_name, "foundation", sleep, emit, masker)


# --------------------------------------------------------------------------------------------------
# Plan and destroy
# --------------------------------------------------------------------------------------------------


def _foundation_outputs(cfn: Any, root: _Root, masker: Masker) -> dict[str, str]:
    if stack_status(cfn, root.stack_name) is None:
        return {}
    return read_outputs(cfn, root, (), masker)


def _plan(
    env: str,
    roots: Sequence[_Root],
    outputs: Mapping[str, str],
    buckets: Sequence[str],
    factory: ClientFactory,
    masker: Masker,
    emit: Emit,
) -> list[str]:
    lines = [f"Destroy plan for {env}: nothing is changed in this mode"]
    cfn = factory("cloudformation", roots[0].region)
    for root in roots:
        if stack_status(cfn, root.stack_name) is None:
            lines.append(f"{root.kind} root: does not exist")
        else:
            lines += _plan_listing(cfn, root.stack_name, root.kind, masker)
    vpc_id = outputs.get(VPC_OUTPUT, "")
    if vpc_id:
        live = live_nat_count(factory("ec2", roots[0].region), vpc_id)
        lines.append(f"NAT gateways live (would be turned off and awaited): {live}")
    lines.append(f"{len(buckets)} log bucket(s) of the app root would be emptied, every version")
    lines.append("nothing is retained in dev: the key is deleted with the stack and shows as pending deletion")
    for line in lines:
        emit(line)
    return lines


def destroy(
    env: str,
    *,
    mode: str,
    factory: ClientFactory,
    emit: Emit,
    sleep: Sleep,
    masker: Masker,
    aws_root: Path = AWS_ROOT,
) -> DestroyResult:
    """Plan or run the destroy of the dev environment."""
    if env != DESTROYABLE_ENV:
        raise ScriptError(f"refusing: only {DESTROYABLE_ENV} can be destroyed")
    if mode not in MODES:
        raise ScriptError(f"unknown mode '{mode}' (expected one of {', '.join(MODES)})")
    entry = environment_entry(read_registry(aws_root), env)
    region = str(entry["region"])
    app = _Root(env, "app", root_stack_name(entry, "app"), region)
    foundation = _Root(env, "foundation", root_stack_name(entry, "foundation"), region)
    cfn = factory("cloudformation", region)
    outputs = _foundation_outputs(cfn, foundation, masker)
    buckets = app_buckets(cfn, app, masker)
    if mode == "plan":
        return DestroyResult(_plan(env, (app, foundation), outputs, buckets, factory, masker, emit))
    function, vpc_id = outputs.get(SWITCH_OUTPUT, NO_SWITCH), outputs.get(VPC_OUTPUT, "")
    if function not in ("", NO_SWITCH) and vpc_id:
        nat_off(factory("lambda", region), factory("ec2", region), function, vpc_id, sleep, emit)
    else:
        emit("NAT step skipped: the foundation root has no switch or VPC output")
    if buckets:
        s3 = factory("s3", region)
        for bucket in buckets:
            empty_bucket(s3, bucket, emit)
    delete_root(cfn, app.stack_name, "app", sleep, emit, masker)
    delete_foundation_if_app_gone(
        cfn, app_name=app.stack_name, foundation_name=foundation.stack_name, sleep=sleep, emit=emit, masker=masker
    )
    return DestroyResult(["Destroy of dev finished; run the leftover check next"], executed=True)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    factory: ClientFactory | None = None,
    sleep: Sleep = time.sleep,
    aws_root: Path = AWS_ROOT,
    emit: Emit = print_line,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--env", required=True)
    parser.add_argument("--mode", choices=MODES, default="plan")
    parser.add_argument("--profile")
    args = parser.parse_args(argv)
    variables = os.environ if environ is None else environ
    masker = Masker(emit)
    try:
        result = destroy(
            args.env,
            mode=args.mode,
            factory=factory or make_client_factory(args.profile),
            emit=emit,
            sleep=sleep,
            masker=masker,
            aws_root=aws_root,
        )
        append_lines(variables.get("GITHUB_STEP_SUMMARY"), [redact(masker.scrub(line)) for line in result.summary])
    except ScriptError as exc:
        print(f"refused: {redact(masker.scrub(str(exc)))}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        # Safety net: the message and arguments of these errors can hold ARNs, account ids or bucket names.
        print(f"failed: unexpected {type(exc).__name__} in the destroy", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
