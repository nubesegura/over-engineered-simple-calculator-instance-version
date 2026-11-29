"""Shared fixtures: a moto EC2 network, a fake CloudFormation client and a fake clock."""

from __future__ import annotations

import io
import logging
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

import handler

GATEWAY_NAME = "ngw-useast2-oecalc-instance-dev"
NETWORK_STACK = "network-stack"
APP_STACK = "app-stack"
TAG_VALUES = {
    "team-owner": "nube-segura",
    "project-name": "over-engineered-calculator",
    "app-name": "calc-api",
    "repo-name": "over-engineered-simple-calculator-instance-version",
    "env-type": "dev",
}


class FakeCloudFormation:
    """Returns configured stack statuses; unknown stacks raise the real error code."""

    def __init__(self) -> None:
        self.statuses: dict[str, str] = {}
        self.calls: list[str] = []

    def describe_stacks(self, StackName: str) -> dict[str, Any]:  # noqa: N803 - boto3 signature
        self.calls.append(StackName)
        if StackName not in self.statuses:
            raise ClientError(
                {"Error": {"Code": "ValidationError", "Message": "does not exist"}},
                "DescribeStacks",
            )
        return {"Stacks": [{"StackName": StackName, "StackStatus": self.statuses[StackName]}]}


@dataclass
class FakeClock:
    """Deterministic remaining time that only moves when the code sleeps."""

    remaining: float = 840.0
    sleeps: list[float] = field(default_factory=list)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.remaining -= seconds

    def remaining_seconds(self) -> float:
        return self.remaining


@dataclass
class Network:
    ec2: Any
    subnet_id: str
    allocation_id: str
    route_table_id: str
    settings: handler.Settings


@pytest.fixture(autouse=True)
def _aws_env() -> Iterator[None]:
    saved = dict(os.environ)
    os.environ.update(
        {
            "AWS_ACCESS_KEY_ID": "testing",
            "AWS_SECRET_ACCESS_KEY": "testing",
            "AWS_DEFAULT_REGION": "us-east-2",
        }
    )
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def network() -> Iterator[Network]:
    with mock_aws():
        ec2 = boto3.client("ec2", region_name="us-east-2")
        vpc = ec2.create_vpc(CidrBlock="10.51.0.0/16")["Vpc"]["VpcId"]
        subnet = ec2.create_subnet(VpcId=vpc, CidrBlock="10.51.0.0/24")["Subnet"]["SubnetId"]
        allocation = ec2.allocate_address(Domain="vpc")["AllocationId"]
        table = ec2.create_route_table(VpcId=vpc)["RouteTable"]["RouteTableId"]
        settings = handler.Settings.from_env(env_for(subnet, allocation, table))
        yield Network(ec2, subnet, allocation, table, settings)


def env_for(subnet: str, allocation: str, table: str) -> dict[str, str]:
    return {
        "PUBLIC_SUBNET_ID": subnet,
        "EIP_ALLOCATION_ID": allocation,
        "PRIVATE_ROUTE_TABLE_ID": table,
        "NETWORK_STACK_NAME": NETWORK_STACK,
        "APP_STACK_NAME": APP_STACK,
        "NAT_GATEWAY_NAME": GATEWAY_NAME,
        "TAG_TEAM_OWNER": TAG_VALUES["team-owner"],
        "TAG_PROJECT_NAME": TAG_VALUES["project-name"],
        "TAG_APP_NAME": TAG_VALUES["app-name"],
        "TAG_REPO_NAME": TAG_VALUES["repo-name"],
        "TAG_ENV_TYPE": TAG_VALUES["env-type"],
    }


@pytest.fixture
def log_lines() -> Iterator[Callable[[], list[str]]]:
    """Capture what the function logs, formatted exactly as in production."""
    stream = io.StringIO()
    capture = logging.StreamHandler(stream)
    capture.setFormatter(handler.logger.handlers[0].formatter)
    handler.logger.addHandler(capture)
    yield lambda: [line for line in stream.getvalue().splitlines() if line]
    handler.logger.removeHandler(capture)


@pytest.fixture
def cfn() -> FakeCloudFormation:
    return FakeCloudFormation()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def make_switch(
    network: Network, cfn: FakeCloudFormation, clock: FakeClock
) -> Callable[..., handler.NatSwitch]:
    def build(
        ec2: Any = None, settings: handler.Settings | None = None, **kwargs: Any
    ) -> handler.NatSwitch:
        return handler.NatSwitch(
            ec2=ec2 or network.ec2,
            cloudformation=cfn,
            settings=settings or network.settings,
            remaining_seconds=clock.remaining_seconds,
            sleep=clock.sleep,
            **kwargs,
        )

    return build


def default_route(ec2: Any, table_id: str) -> dict[str, Any] | None:
    tables = ec2.describe_route_tables(RouteTableIds=[table_id])["RouteTables"]
    for route in tables[0]["Routes"]:
        if route.get("DestinationCidrBlock") == "0.0.0.0/0":
            return dict(route)
    return None


def live_gateways(ec2: Any) -> list[dict[str, Any]]:
    gateways = ec2.describe_nat_gateways()["NatGateways"]
    return [g for g in gateways if g["State"] in ("pending", "available")]
