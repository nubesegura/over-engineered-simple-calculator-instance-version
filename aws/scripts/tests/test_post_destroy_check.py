"""Post-destroy check: leftovers by tag, direct NAT and address lookups, reserved names, retries and exit codes."""

from __future__ import annotations

from typing import Any

import pytest

import post_destroy_check
from fakes import FakeFactory, FakeSsm, Output, client_error
from iac_common import ScriptError, read_registry
from support import REAL_AWS

REPO = str(read_registry(REAL_AWS)["repository"])
KEY_ARN = "arn:aws:kms:us-east-2:123456789012:key/0fake-key"
SECRET_ARN = "arn:aws:secretsmanager:us-east-2:123456789012:secret:fake-secret"
QUEUE_ARN = "arn:aws:sqs:us-east-2:123456789012:fake-queue"
NAT_ARN = "arn:aws:ec2:us-east-2:123456789012:natgateway/nat-0fake1"


class Ec2:
    def __init__(self) -> None:
        self.nats: list[dict[str, str]] = []
        self.addresses: list[dict[str, str]] = []
        self.filters: list[Any] = []

    def describe_nat_gateways(self, **kwargs: Any) -> dict[str, Any]:
        self.filters.append(kwargs["Filter"])
        return {"NatGateways": self.nats}

    def describe_addresses(self, **kwargs: Any) -> dict[str, Any]:
        return {"Addresses": self.addresses}


class Tagging:
    def __init__(self) -> None:
        self.arns: list[str] = []
        self.paged = False
        self.tag_filters: Any = None

    def get_resources(self, **kwargs: Any) -> dict[str, Any]:
        self.tag_filters = kwargs["TagFilters"]
        if self.paged and not kwargs["PaginationToken"]:
            return {"ResourceTagMappingList": [{"ResourceARN": a} for a in self.arns[:1]], "PaginationToken": "t"}
        items = self.arns[1:] if self.paged else self.arns
        return {"ResourceTagMappingList": [{"ResourceARN": a} for a in items], "PaginationToken": ""}


class Kms:
    def __init__(self) -> None:
        self.state = "PendingDeletion"
        self.error: str | None = None
        self.aliases: list[str] = []

    def describe_key(self, **kwargs: Any) -> dict[str, Any]:
        if self.error:
            raise client_error(self.error, operation="DescribeKey")
        return {"KeyMetadata": {"KeyState": self.state}}

    def list_aliases(self, **kwargs: Any) -> dict[str, Any]:
        return {"Aliases": [{"AliasName": a} for a in self.aliases]}


class Secrets:
    def __init__(self) -> None:
        self.deleted = True
        self.error: str | None = None

    def describe_secret(self, **kwargs: Any) -> dict[str, Any]:
        if self.error:
            raise client_error(self.error, operation="DescribeSecret")
        return {"DeletedDate": "2026-12-01"} if self.deleted else {}


class World:
    def __init__(self) -> None:
        self.ec2, self.tagging, self.kms, self.secrets = Ec2(), Tagging(), Kms(), Secrets()
        self.ssm = FakeSsm()
        self.factory = FakeFactory(
            ec2=self.ec2, resourcegroupstaggingapi=self.tagging, kms=self.kms, secretsmanager=self.secrets, ssm=self.ssm
        )
        self.out = Output()
        self.sleeps: list[float] = []

    def run(self, retries: int = 1, env: str = "dev") -> int:
        return post_destroy_check.run(
            env,
            factory=self.factory,
            retries=retries,
            wait=5,
            sleep=self.sleeps.append,
            emit=self.out,
            aws_root=REAL_AWS,
        )


@pytest.fixture
def world() -> World:
    return World()


def test_nothing_left_is_exit_0(world: World) -> None:
    assert world.run() == 0
    assert "LEFT OVER: 0" in world.out.text
    assert world.tagging.tag_filters == [
        {"Key": "repo-name", "Values": [REPO]},
        {"Key": "env-type", "Values": ["dev"]},
    ]


def test_live_nat_and_address_are_left_over(world: World) -> None:
    world.ec2.nats = [{"NatGatewayId": "nat-0fake1", "State": "available"}]
    world.ec2.addresses = [{"AllocationId": "eipalloc-0fake1"}]
    assert world.run() == 1
    assert "nat gateway: nat-0fake1 (available)" in world.out.text
    assert "elastic ip: eipalloc-0fake1" in world.out.text


def test_tagged_resources_are_classified_without_account_or_arn(world: World) -> None:
    world.tagging.arns = [KEY_ARN, SECRET_ARN, QUEUE_ARN, NAT_ARN]
    world.tagging.paged = True
    assert world.run() == 1
    text = world.out.text
    assert "tagged resource: sqs:fake-queue" in text
    assert "pending deletion: kms:key/0fake-key" in text
    assert "pending deletion: secretsmanager:secret:fake-secret" in text
    assert "natgateway" not in text  # looked up directly
    assert "123456789012" not in text and "arn:aws" not in text


def test_key_and_secret_not_pending_are_left(world: World) -> None:
    world.kms.state = "Enabled"
    world.secrets.deleted = False
    world.tagging.arns = [KEY_ARN, SECRET_ARN]
    assert world.run() == 1
    assert world.out.text.count("tagged resource:") == 2


def test_gone_resources_are_tombstones(world: World) -> None:
    world.kms.error = "NotFoundException"
    world.secrets.error = "ResourceNotFoundException"
    world.tagging.arns = [KEY_ARN, SECRET_ARN]
    assert world.run() == 0
    assert "Tombstones already gone (not counted): 2" in world.out.text


def test_other_errors_propagate(world: World) -> None:
    world.kms.error = "AccessDeniedException"
    world.tagging.arns = [KEY_ARN]
    with pytest.raises(Exception, match="AccessDenied"):
        world.run()


def test_reserved_names_that_still_exist_are_left(world: World) -> None:
    registry = read_registry(REAL_AWS)["mustNotExist"]["dev"]
    world.ssm.values = {registry["ssmParameters"][0]: "v"}
    world.kms.aliases = [registry["kmsAliases"][0]]
    assert world.run() == 1
    assert "reserved name: ssm parameter" in world.out.text
    assert "reserved name: kms alias" in world.out.text


def test_retries_wait_between_passes_and_stop_when_clean(world: World) -> None:
    world.ec2.nats = [{"NatGatewayId": "nat-0fake1", "State": "deleting"}]
    original = world.ec2.describe_nat_gateways

    def clears_after_first(**kwargs: Any) -> dict[str, Any]:
        result = original(**kwargs)
        world.ec2.nats = []
        return result

    world.ec2.describe_nat_gateways = clears_after_first  # type: ignore[method-assign]
    assert world.run(retries=3) == 0
    assert world.sleeps == [5]
    assert "pass 1: 1 left, waiting 5s" in world.out.text


def test_last_pass_is_reported_when_still_left(world: World) -> None:
    world.ec2.addresses = [{"AllocationId": "eipalloc-0fake1"}]
    assert world.run(retries=2) == 1
    assert world.sleeps == [5]


def test_listing_is_capped(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(post_destroy_check, "MAX_LISTED", 1)
    world.ec2.addresses = [{"AllocationId": "eipalloc-1"}, {"AllocationId": "eipalloc-2"}]
    world.run()
    assert "1 more not listed" in world.out.text


@pytest.mark.parametrize(
    ("kind", "found", "left"),
    [
        ("vpc", [], False),
        ("vpc", [{"VpcId": "vpc-0fake1"}], True),
        ("security-group", [], False),
        ("instance", [{"Instances": [{"State": {"Name": "terminated"}}]}], False),
        ("instance", [{"Instances": [{"State": {"Name": "running"}}]}], True),
        ("vpc-endpoint", [{"State": "deleted"}], False),
    ],
)
def test_an_ec2_resource_counts_only_while_it_exists(world: World, kind: str, found: list[Any], left: bool) -> None:
    method, key, _ = post_destroy_check.EC2_LOOKUPS[kind]
    setattr(world.ec2, method, lambda **kwargs: {key: found})
    world.tagging.arns = [f"arn:aws:ec2:us-east-2:123456789012:{kind}/x-0fake1"]
    assert world.run() == int(left)


def test_a_missing_launch_template_is_gone_and_an_access_error_is_not(world: World) -> None:
    code = ["InvalidLaunchTemplateId.NotFound"]

    def describe(**kwargs: Any) -> dict[str, Any]:
        raise client_error(code[0], operation="DescribeLaunchTemplates")

    world.ec2.describe_launch_templates = describe  # type: ignore[attr-defined]
    world.tagging.arns = ["arn:aws:ec2:us-east-2:123456789012:launch-template/lt-0fake1"]
    assert world.run() == 0
    code[0] = "UnauthorizedOperation"
    with pytest.raises(Exception, match="UnauthorizedOperation"):
        world.run()


def test_prod_is_refused(world: World) -> None:
    with pytest.raises(ScriptError, match="only dev"):
        world.run(env="prod")


def test_main_exit_codes(world: World) -> None:
    ok = post_destroy_check.main(["--env", "dev"], factory=world.factory, emit=world.out, aws_root=REAL_AWS)
    assert ok == 0
    world.ec2.addresses = [{"AllocationId": "eipalloc-0fake1"}]
    left = post_destroy_check.main(["--env", "dev"], factory=world.factory, emit=world.out, aws_root=REAL_AWS)
    assert left == 1


def test_main_cannot_complete_is_exit_2(world: World) -> None:
    def boom(**kwargs: Any) -> dict[str, Any]:
        raise client_error("UnauthorizedOperation", operation="DescribeNatGateways")

    world.ec2.describe_nat_gateways = boom  # type: ignore[method-assign]
    assert post_destroy_check.main(["--env", "dev"], factory=world.factory, emit=world.out, aws_root=REAL_AWS) == 2
    assert "UnauthorizedOperation" in world.out.text
    prod = post_destroy_check.main(["--env", "prod"], factory=world.factory, emit=world.out, aws_root=REAL_AWS)
    assert prod == 2
    assert "only dev" in world.out.text


def test_main_missing_registry_key_is_exit_2(world: World, tmp_path: Any) -> None:
    (tmp_path / "cloudformation" / "templates").mkdir(parents=True)
    (tmp_path / "cloudformation" / "templates" / "stacks.json").write_text("[]", encoding="utf-8")
    assert post_destroy_check.main(["--env", "dev"], factory=world.factory, emit=world.out, aws_root=tmp_path) == 2
