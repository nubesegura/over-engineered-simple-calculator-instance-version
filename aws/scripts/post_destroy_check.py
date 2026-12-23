#!/usr/bin/env python3
"""Read-only check that nothing of this repository is left in dev after a destroy (spec 004 R10).

1. NAT gateways and Elastic IPs carrying the repository tags, looked up directly (the tagging index lags and a NAT
   gateway in State=deleted stays visible for about an hour): a gateway that is pending, available or deleting and
   any Elastic IP of the repository is a leftover.
2. Every other resource the Resource Groups Tagging API lists with the `repo-name` and `env-type` tags. A listed
   resource that is gone does not count; a KMS key or a secret in pending deletion is labelled, not counted.
3. The `mustNotExist` names of the registry (SSM parameters, KMS aliases) must be gone.

Only list, describe and get calls are made. The output holds no account id, ARN or bucket name. `IAC_TOOL` is not
read. Only dev is accepted.

Exit codes: 0 nothing left; 1 something is left after the last pass; 2 the check could not be completed.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from front_checks import _alias_exists, _parameter_exists
from iac_common import (
    AWS_ROOT,
    ClientFactory,
    Emit,
    ScriptError,
    Sleep,
    aws_error,
    environment_entry,
    error_code,
    make_client_factory,
    print_line,
    read_registry,
    redact,
)

DESTROYABLE_ENV = "dev"
LIVE_NAT_STATES = ["pending", "available", "deleting"]
DIRECT_KINDS = ("natgateway", "elastic-ip")  # looked up directly, so the tagging pass skips them
MAX_LISTED = 60
ABSENT_CODES = frozenset({"NotFoundException", "ResourceNotFoundException", "InvalidLaunchTemplateId.NotFound"})
# EC2 resource type of an ARN -> (describe call, key of its answer, id filter). The tagging index keeps tombstones of
# deleted resources. An id filter answers an empty list for a resource that is gone; a type not listed here counts.
EC2_LOOKUPS = {
    "instance": ("describe_instances", "Reservations", "instance-id"),
    "volume": ("describe_volumes", "Volumes", "volume-id"),
    "network-interface": ("describe_network_interfaces", "NetworkInterfaces", "network-interface-id"),
    "vpc": ("describe_vpcs", "Vpcs", "vpc-id"),
    "subnet": ("describe_subnets", "Subnets", "subnet-id"),
    "security-group": ("describe_security_groups", "SecurityGroups", "group-id"),
    "security-group-rule": ("describe_security_group_rules", "SecurityGroupRules", "security-group-rule-id"),
    "route-table": ("describe_route_tables", "RouteTables", "route-table-id"),
    "internet-gateway": ("describe_internet_gateways", "InternetGateways", "internet-gateway-id"),
    "vpc-endpoint": ("describe_vpc_endpoints", "VpcEndpoints", "vpc-endpoint-id"),
    "network-acl": ("describe_network_acls", "NetworkAcls", "network-acl-id"),
    "vpc-flow-log": ("describe_flow_logs", "FlowLogs", "flow-log-id"),
    "launch-template": ("describe_launch_templates", "LaunchTemplates", ""),
}


@dataclass
class Findings:
    """One pass: leftovers, labelled residues that are expected, and tombstones, as (category, item) pairs."""

    left: list[tuple[str, str]] = field(default_factory=list)
    expected: list[tuple[str, str]] = field(default_factory=list)
    stale: int = 0


def _short(arn: str) -> str:
    """`service:resource` of an ARN, without partition, region or account."""
    parts = arn.split(":", 5)
    return f"{parts[2]}:{parts[5]}" if len(parts) > 5 else arn


def _ec2_exists(ec2: Any, resource: str) -> bool:
    """False only when EC2 says the resource is gone; any other error propagates."""
    kind, _, identifier = resource.partition("/")
    if kind not in EC2_LOOKUPS:
        return True
    method, key, name = EC2_LOOKUPS[kind]
    query: dict[str, Any] = {"LaunchTemplateIds": [identifier]}
    if name:
        parameter = "Filter" if kind == "vpc-flow-log" else "Filters"
        query = {parameter: [{"Name": name, "Values": [identifier]}]}
    items = getattr(ec2, method)(**query)[key]
    if kind == "instance":
        items = [i for r in items for i in r["Instances"] if i["State"]["Name"] != "terminated"]
    if kind == "vpc-endpoint":
        items = [i for i in items if str(i.get("State", "")).lower() != "deleted"]
    return bool(items)


def _classify(arn: str, factory: ClientFactory, region: str) -> str:
    """`left`, `expected` (pending deletion) or `stale` (already gone) for one tagged resource."""
    service, resource = arn.split(":")[2], arn.split(":", 5)[5]
    try:
        if service == "kms" and resource.startswith("key/"):
            state = factory("kms", region).describe_key(KeyId=arn)["KeyMetadata"]["KeyState"]
            return "expected" if state == "PendingDeletion" else "left"
        if service == "secretsmanager":
            deleted = factory("secretsmanager", region).describe_secret(SecretId=arn).get("DeletedDate")
            return "expected" if deleted else "left"
        if service == "ec2" and not _ec2_exists(factory("ec2", region), resource):
            return "stale"
    except ClientError as exc:
        if error_code(exc) in ABSENT_CODES:
            return "stale"
        raise
    return "left"


def _tagged_arns(tagging: Any, repo_name: str, env: str) -> list[str]:
    filters = [{"Key": "repo-name", "Values": [repo_name]}, {"Key": "env-type", "Values": [env]}]
    arns: list[str] = []
    token = ""
    while True:
        page = tagging.get_resources(TagFilters=filters, PaginationToken=token)
        arns += [str(item["ResourceARN"]) for item in page.get("ResourceTagMappingList", [])]
        token = page.get("PaginationToken", "")
        if not token:
            return arns


def _reserved_names(registry: dict[str, Any], env: str, factory: ClientFactory, region: str) -> list[tuple[str, str]]:
    names = (registry.get("mustNotExist") or {}).get(env) or {}
    found: list[tuple[str, str]] = []
    ssm = factory("ssm", region)
    found += [
        ("reserved name", f"ssm parameter {n}") for n in names.get("ssmParameters", []) if _parameter_exists(ssm, n)
    ]
    kms = factory("kms", region)
    found += [("reserved name", f"kms alias {n}") for n in names.get("kmsAliases", []) if _alias_exists(kms, n)]
    return found


def collect(registry: dict[str, Any], env: str, region: str, factory: ClientFactory) -> Findings:
    """One read-only pass."""
    repo_name = str(registry["repository"])
    findings = Findings()
    ec2 = factory("ec2", region)
    tags = [{"Name": "tag:repo-name", "Values": [repo_name]}, {"Name": "tag:env-type", "Values": [env]}]
    gateways = ec2.describe_nat_gateways(Filter=[*tags, {"Name": "state", "Values": LIVE_NAT_STATES}])
    findings.left += [("nat gateway", f"{item['NatGatewayId']} ({item['State']})") for item in gateways["NatGateways"]]
    findings.left += [
        ("elastic ip", str(item["AllocationId"])) for item in ec2.describe_addresses(Filters=tags)["Addresses"]
    ]
    for arn in _tagged_arns(factory("resourcegroupstaggingapi", region), repo_name, env):
        if arn.split(":", 5)[5].partition("/")[0] in DIRECT_KINDS:
            continue
        outcome = _classify(arn, factory, region)
        if outcome == "stale":
            findings.stale += 1
        elif outcome == "expected":
            findings.expected.append(("pending deletion", _short(arn)))
        else:
            findings.left.append(("tagged resource", _short(arn)))
    findings.left += _reserved_names(registry, env, factory, region)
    return findings


def _report(findings: Findings, repo_name: str, env: str, emit: Emit) -> None:
    emit(f"Post-destroy check: repo-name={repo_name} env={env} (read-only)")
    for title, rows in (("LEFT OVER", findings.left), ("Pending deletion (labelled, not counted)", findings.expected)):
        emit(f"{title}: {len(rows)}")
        for category, item in rows[:MAX_LISTED]:
            emit(redact(f"  - {category}: {item}"))
        if len(rows) > MAX_LISTED:
            emit(f"  ... {len(rows) - MAX_LISTED} more not listed")
    emit(f"Tombstones already gone (not counted): {findings.stale}")


def run(
    env: str,
    *,
    factory: ClientFactory,
    retries: int,
    wait: float,
    sleep: Sleep,
    emit: Emit,
    aws_root: Path = AWS_ROOT,
) -> int:
    """Up to `retries` passes while something is left (deletes lag); the last pass is reported."""
    if env != DESTROYABLE_ENV:
        raise ScriptError(f"refusing: only {DESTROYABLE_ENV} is checked after a destroy")
    registry = read_registry(aws_root)
    region = str(environment_entry(registry, env)["region"])
    passes = max(retries, 1)
    findings = Findings()
    for attempt in range(1, passes + 1):
        findings = collect(registry, env, region, factory)
        if not findings.left or attempt == passes:
            break
        emit(f"pass {attempt}: {len(findings.left)} left, waiting {wait:g}s")
        sleep(wait)
    _report(findings, str(registry["repository"]), env, emit)
    return 1 if findings.left else 0


def main(
    argv: Sequence[str] | None = None,
    *,
    factory: ClientFactory | None = None,
    sleep: Sleep = time.sleep,
    emit: Emit = print_line,
    aws_root: Path = AWS_ROOT,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--env", required=True)
    parser.add_argument("--retries", type=int, default=1, help="passes while something is left (deletes can lag)")
    parser.add_argument("--wait", type=float, default=60, help="seconds between passes")
    parser.add_argument("--profile")
    args = parser.parse_args(argv)
    try:
        return run(
            args.env,
            factory=factory or make_client_factory(args.profile),
            retries=args.retries,
            wait=args.wait,
            sleep=sleep,
            emit=emit,
            aws_root=aws_root,
        )
    except (ClientError, BotoCoreError) as exc:
        emit(f"cannot complete the check: {aws_error(exc)}")
    except (ScriptError, KeyError) as exc:
        emit(f"cannot complete the check: {redact(str(exc)) if isinstance(exc, ScriptError) else type(exc).__name__}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
