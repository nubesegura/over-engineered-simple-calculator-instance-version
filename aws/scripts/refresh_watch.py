#!/usr/bin/env python3
"""Server replacement of the dev Terraform path: start an instance refresh and follow it (spec 005, ADR 0010).

`--check` only fails while a refresh is active. No identifier or AWS message is printed.
Exit codes: 0 done or nothing to do; 1 refused or the new version is not in service; 2 an AWS call failed.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError, HTTPClientError
from botocore.exceptions import ConnectionError as BotoConnectionError

import iac_common as iac
from iac_common import Emit, ScriptError, Sleep

POLL_SECONDS = 15
LIMIT_SECONDS = 900  # for the refresh, and again for the return
MAX_POLLS = LIMIT_SECONDS // POLL_SECONDS + 1
Result = tuple[int, list[str]]  # exit code and summary lines
ENDED = frozenset({"Successful", "Failed", "Cancelled", "RollbackFailed", "RollbackSuccessful"})
# Error codes the next poll can try again. No active refresh on rollback means it has just ended.
RETRY = re.compile(
    "Throttl|RequestLimit|ResourceContention|ServiceUnavailable|InternalFailure|ActiveInstanceRefreshNotFound"
)
PREFERENCES = {"MinHealthyPercentage": 100, "MaxHealthyPercentage": 100, "SkipMatching": True, "AutoRollback": True}
RUNBOOK = (
    "Runbook: aws autoscaling describe-instance-refreshes --auto-scaling-group-name {0} ; if one is active: aws "
    "autoscaling rollback-instance-refresh --auto-scaling-group-name {0} ; wait for RollbackSuccessful and run again"
)


def read_group(asg: Any, group: str) -> dict[str, Any] | None:
    groups = asg.describe_auto_scaling_groups(AutoScalingGroupNames=[group])["AutoScalingGroups"]
    return groups[0] if groups else None


def active_refresh(asg: Any, group: str) -> bool:
    """An unknown status counts as active."""
    refreshes = asg.describe_instance_refreshes(AutoScalingGroupName=group)["InstanceRefreshes"]
    return any(item["Status"] not in ENDED for item in refreshes)


def tolerate(call: Callable[[], Any], emit: Emit) -> Any:
    """The result of the call, or None when the next poll can try again."""
    try:
        return call()
    except (ClientError, BotoCoreError) as exc:
        transient = isinstance(exc, (BotoConnectionError, HTTPClientError))
        if not (transient or RETRY.search(iac.aws_error(exc))):
            raise
        emit(f"will try again: {iac.aws_error(exc)}")
        return None


def follow(asg: Any, group: str, refresh_id: str, sleep: Sleep, clock: Callable[[], float], emit: Emit) -> str:
    """Poll to the end, asking for the rollback at the limit; returns the last status read."""

    def read() -> str | None:
        answer = asg.describe_instance_refreshes(AutoScalingGroupName=group, InstanceRefreshIds=[refresh_id])
        found = answer["InstanceRefreshes"]  # empty while the new refresh is not visible yet
        return str(found[0]["Status"]) if found else None

    roll_back = partial(asg.rollback_instance_refresh, AutoScalingGroupName=group)
    status, returning, deadline = "Unknown", False, clock() + LIMIT_SECONDS
    for poll in range(1, 2 * MAX_POLLS + 1):
        status = tolerate(read, emit) or status
        if status in ENDED:
            break
        # A status that cannot be read does not postpone the rollback.
        due = status != "RollbackInProgress" and (clock() >= deadline or poll >= MAX_POLLS)
        if due and not returning:
            emit("limit of 15 minutes reached: rolling back")
        if not returning and (status == "RollbackInProgress" or (due and tolerate(roll_back, emit) is not None)):
            returning, deadline = True, clock() + LIMIT_SECONDS
        elif clock() >= deadline + (0 if returning else LIMIT_SECONDS):
            break
        sleep(POLL_SECONDS)
    return status


def replace(asg: Any, args: argparse.Namespace, sleep: Sleep, clock: Callable[[], float], emit: Emit) -> Result:
    group, latest = str(args.group), str(args.latest_version)
    if not args.launch_template_id or not latest.isdigit():
        raise ScriptError("--launch-template-id and a numeric --latest-version are needed")
    found = read_group(asg, group)
    if found is None:
        raise ScriptError(f"the group {group} does not exist")
    template = found.get("LaunchTemplate") or {}
    if template.get("LaunchTemplateId") != args.launch_template_id:
        raise ScriptError("the group does not use the launch template of the compute unit")
    if active_refresh(asg, group):
        raise ScriptError(f"another instance refresh is active. {RUNBOOK.format(group)}")
    if str(template.get("Version")) == latest:
        return 0, [f"nothing to do: the group is on the latest version {latest}"]
    if found["DesiredCapacity"] >= found["MaxSize"]:
        raise ScriptError("the group is at its maximum size: wait for the scale-in and run again, or raise max_size")
    try:
        refresh_id = asg.start_instance_refresh(
            AutoScalingGroupName=group,
            Strategy="Rolling",
            DesiredConfiguration={"LaunchTemplate": {"LaunchTemplateId": args.launch_template_id, "Version": latest}},
            Preferences=PREFERENCES,
        )["InstanceRefreshId"]
        emit(f"instance refresh started towards version {latest}")
        status = follow(asg, group, refresh_id, sleep, clock, emit)
        emit(f"instance refresh ended: {status}")  # kept in the log if the next read fails
        current = str(((read_group(asg, group) or {}).get("LaunchTemplate") or {}).get("Version"))
    except ClientError, BotoCoreError:
        emit(RUNBOOK.format(group))
        raise
    lines = [f"instance refresh ended: {status}", f"group version {current}, latest version {latest}"]
    if status not in ("Successful", "RollbackSuccessful"):
        lines.append(f"this needs the owner. {RUNBOOK.format(group)}")
    return (0 if status == "Successful" and current == latest else 1), lines


def main(
    argv: Sequence[str] | None = None,
    *,
    factory: iac.ClientFactory | None = None,
    sleep: Sleep = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    emit: Emit = iac.print_line,
    environ: Mapping[str, str] = os.environ,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--group", required=True)
    parser.add_argument("--launch-template-id")
    parser.add_argument("--latest-version", default="")
    parser.add_argument("--check", action="store_true", help="only fail when a refresh is active")
    parser.add_argument("--profile")
    args = parser.parse_args(argv)
    try:
        region = str(iac.environment_entry(iac.read_registry(), "dev")["region"])
        asg = (factory or iac.make_client_factory(args.profile))("autoscaling", region)
        if not args.check:
            code, lines = replace(asg, args, sleep, clock, emit)
        elif read_group(asg, args.group) is None:
            code, lines = 0, [f"the group {args.group} does not exist yet: nothing to check"]
        elif active_refresh(asg, args.group):
            code, lines = 1, [f"an instance refresh is active: stopping. {RUNBOOK.format(args.group)}"]
        else:
            code, lines = 0, ["no instance refresh is active"]
    except (ClientError, BotoCoreError) as exc:
        code, lines = 2, [f"cannot complete: {iac.aws_error(exc)}"]
    except ScriptError as exc:
        code, lines = 1, [f"refused: {exc}"]
    emit("\n".join(lines))
    iac.append_lines(environ.get("GITHUB_STEP_SUMMARY"), lines)
    return code


if __name__ == "__main__":
    sys.exit(main())
