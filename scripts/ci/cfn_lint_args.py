#!/usr/bin/env python3
"""Prints the `Name=value` arguments of `cfn-lint --parameters` for a template and an environment.

Usage: python scripts/ci/cfn_lint_args.py <template> <parameter file>

Every parameter the template declares gets the value of the parameter file. A declared parameter
without a default that the file does not hold (a value the deploy script reads at run time, or a
nested template input) gets a placeholder of the right shape, so the lint resolves the environment
conditions (dev and prod) of the template. Needs PyYAML (the dev environment of ci_local.sh).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import yaml

PLACEHOLDERS = (
    ("VpcId", "vpc-0123456789abcdef0"),
    ("SubnetAId", "subnet-0123456789abcdef0"),
    ("SubnetBId", "subnet-0123456789abcdef1"),
    ("EndpointId", "vpce-0123456789abcdef0"),
    ("NatGatewayId", "nat-0123456789abcdef0"),
    ("KeyArn", "arn:aws:kms:us-east-2:123456789012:key/00000000-0000-0000-0000-000000000000"),
    ("TableArn", "arn:aws:dynamodb:us-east-2:123456789012:table/placeholder"),
    ("BusArn", "arn:aws:events:us-east-2:123456789012:event-bus/placeholder"),
    ("QueueArn", "arn:aws:sqs:us-east-2:123456789012:placeholder"),
    ("TopicArn", "arn:aws:sns:us-east-2:123456789012:placeholder"),
)


class _Loader(yaml.SafeLoader):
    """Safe YAML loader that accepts the short intrinsic tags (`!Ref`, `!Sub`, ...)."""


def _ignore_tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Any:
    del suffix
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)  # type: ignore[arg-type]


_Loader.add_multi_constructor("!", _ignore_tag)


def placeholder(name: str, spec: dict[str, Any]) -> str:
    """A value of the right shape for a declared parameter the parameter file does not hold."""
    if spec.get("Type") == "Number":
        return "1"
    for suffix, value in PLACEHOLDERS:
        if name.endswith(suffix):
            return value
    return "placeholder"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: cfn_lint_args.py <template> <parameter file>", file=sys.stderr)
        return 2
    template = yaml.load(Path(argv[0]).read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506 - safe subclass
    values = json.loads(Path(argv[1]).read_text(encoding="utf-8"))["Parameters"]
    for name, spec in (template.get("Parameters") or {}).items():
        if name in values:
            print(f"{name}={values[name]}")
        elif "Default" not in spec:
            print(f"{name}={placeholder(name, spec)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
