#!/usr/bin/env python3
"""NAT switch of the dev Terraform path, driven by the unit outputs (spec 005).

`on` and `off` read the `terragrunt output -json` files of `--outputs`. A unit that was not read counts as not applied.
No identifier is printed. Exit codes: 0 done; 1 refused or failed.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from datetime import time as time_of_day
from pathlib import Path
from zoneinfo import ZoneInfo

import cfn_deploy
import cfn_destroy
from front_checks import Clock, FrontCheckError, check_night_window
from iac_common import (
    AWS_ROOT,
    NAT_TIME_ZONE,
    ClientFactory,
    Emit,
    ScriptError,
    Sleep,
    environment_entry,
    make_client_factory,
    print_line,
    read_registry,
)
from tf_steps import ENV, tf_output

# The schedules of 08:00 (on) and 08:15 (check) would recreate a gateway while a destroy runs.
MORNING = (time_of_day(7, 30), time_of_day(8, 20))


def _region(aws_root: Path) -> str:
    return str(environment_entry(read_registry(aws_root), ENV)["region"])


def _now() -> datetime:
    return datetime.now(UTC)


def nat_on(
    outputs: Path, *, factory: ClientFactory, emit: Emit, clock: Clock = _now, aws_root: Path = AWS_ROOT
) -> None:
    """Turn the NAT gateway on before the first server needs it."""
    check_night_window(ENV, clock)
    function = tf_output(outputs, "nat-scheduler", "function_name")
    if not function:
        raise ScriptError("the nat-scheduler unit has no NAT switch function")
    client = factory("lambda", _region(aws_root))
    cfn_deploy.nat_on(client, ENV, {cfn_deploy.SWITCH_OUTPUT: function}, emit)


def nat_off(
    outputs: Path,
    *,
    factory: ClientFactory,
    emit: Emit,
    sleep: Sleep = time.sleep,
    clock: Clock = _now,
    aws_root: Path = AWS_ROOT,
    before_destroy: bool = False,
) -> None:
    """Turn the NAT gateway off and wait until none is live, before anything is destroyed."""
    local = clock().astimezone(ZoneInfo(NAT_TIME_ZONE)).time()
    if before_destroy and MORNING[0] <= local < MORNING[1]:
        raise ScriptError(
            f"the morning NAT schedules would turn the gateway on again: start before {MORNING[0]:%H:%M} or after "
            f"{MORNING[1]:%H:%M} {NAT_TIME_ZONE}"
        )
    vpc_id = tf_output(outputs, "network", "vpc_id")
    if not vpc_id:
        emit("NAT step skipped: the network unit has no VPC")
        return
    region = _region(aws_root)
    function = tf_output(outputs, "nat-scheduler", "function_name")
    ec2 = factory("ec2", region)
    if function:
        cfn_destroy.nat_off(factory("lambda", region), ec2, function, vpc_id, sleep, emit)
    elif cfn_destroy.live_nat_count(ec2, vpc_id):
        raise ScriptError("there is a live NAT gateway and no switch function to turn it off")


def main(argv: Sequence[str] | None = None, *, factory: ClientFactory | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("action", choices=("on", "off"))
    parser.add_argument("--outputs", required=True, type=Path)
    parser.add_argument("--before-destroy", action="store_true", help="off: refuse close to the morning schedules")
    args = parser.parse_args(argv)
    try:
        clients = factory or make_client_factory()
        if args.action == "on":
            nat_on(args.outputs, factory=clients, emit=print_line)
        else:
            nat_off(args.outputs, factory=clients, emit=print_line, before_destroy=args.before_destroy)
    except (ScriptError, FrontCheckError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        # Safety net: the message and arguments of these errors can hold ARNs or account ids.
        print(f"failed: unexpected {type(exc).__name__} in the NAT step", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
