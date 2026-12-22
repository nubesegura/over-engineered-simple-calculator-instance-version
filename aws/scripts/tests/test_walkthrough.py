"""Offline walkthrough of the pipeline on one in-memory account (spec 004: R5-R7, R10-R12, R15).

Review-only, a first dev deploy, the prod gate, the destroy plan and the destroy all run against the same
fake account (deploy_world), with one switch fake that handles both the "on" and the "off" action.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from test_cfn_deploy import environ, parameters, run_deploy

import cfn_destroy
from deploy_world import FakeEc2, World
from fakes import FakeFactory, Output
from iac_common import ScriptError
from mask import Masker


class Nat(FakeEc2):
    """EC2 fake: the NAT gateway count follows the switch."""

    def __init__(self) -> None:
        super().__init__()
        self.live = 0

    def describe_nat_gateways(self, **kwargs: Any) -> dict[str, Any]:
        return {"NatGateways": [{"NatGatewayId": f"nat-{i}"} for i in range(self.live)]}


class Switch:
    """The NAT switch function: turns the fake gateway on or off and answers with the outcome."""

    def __init__(self, events: list[str], nat: Nat) -> None:
        self.events, self.nat = events, nat
        self.calls: list[dict[str, Any]] = []

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        action = json.loads(kwargs["Payload"])["action"]
        self.calls.append(kwargs)
        self.events.append(f"nat_{action}")
        self.nat.live = 1 if action == "on" else 0
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps({"action": action, "outcome": action}).encode())}


@pytest.fixture
def account(tmp_path: Path) -> tuple[World, Nat, Switch]:
    world = World(tmp_path)
    nat = Nat()
    switch = Switch(world.events, nat)
    world.factory = FakeFactory(cloudformation=world.cfn, s3=object(), ssm=world.ssm, ec2=nat, **{"lambda": switch})
    return world, nat, switch


def destroy(world: World, mode: str) -> tuple[cfn_destroy.DestroyResult, Output]:
    out = Output()
    result = cfn_destroy.destroy(
        "dev", mode=mode, factory=world.factory, emit=out, sleep=world.sleep, masker=Masker(out)
    )
    return result, out


def test_dev_review_then_deploy_then_prod_gate_then_destroy_plan_then_destroy(
    account: tuple[World, Nat, Switch], aws_tree: Path
) -> None:
    world, nat, switch = account

    # 1. review-only on an empty account: the foundation is reviewed, nothing is created, the shell is removed
    review = run_deploy(world, aws_tree, mode="review-only")
    assert review.executed == {"foundation": False}  # the app cannot be reviewed before the foundation exists
    assert not any(event.startswith("execute") for event in world.events)
    assert "delete_stack:foundation" in world.events  # the empty REVIEW_IN_PROGRESS shell
    assert world.cfn.status[world.foundation] == "DELETE_IN_PROGRESS"
    for _ in range(3):  # CloudFormation finishes the deletion of the shell
        try:
            world.cfn.describe_stacks(StackName=world.foundation)
        except ClientError:
            break
    assert world.cfn.status[world.foundation] is None
    world.events.clear()

    # 2. first dev deploy: foundation created, NAT switched on, outputs flow into the app parameters, app created
    deploy = run_deploy(world, aws_tree, mode="deploy")
    assert deploy.executed == {"foundation": True, "app": True}
    assert world.cfn.status[world.foundation] == "CREATE_COMPLETE"
    assert world.cfn.status[world.app] == "CREATE_COMPLETE"
    assert world.events.index("execute:foundation") < world.events.index("nat_on") < world.events.index("package:app")
    assert nat.live == 1
    assert switch.calls[0]["FunctionName"] == world.cfn.outputs["SwitchFunctionName"]
    app = parameters(world, world.app)
    assert app["VpcId"] == world.cfn.outputs["VpcId"]
    assert app["KeyArn"] == world.cfn.outputs["KeyArn"]
    assert world.cfn.policies == {}  # dev sets no stack policy
    world.events.clear()

    # 3. a prod deploy without the dev rehearsal is refused before any change
    prod = World(world.tmp_path, env="prod")
    with pytest.raises(ScriptError, match="PROD_NESTED_POLICY_REHEARSAL"):
        run_deploy(prod, aws_tree, env="prod", variables=environ())
    assert prod.events == []

    # 4. destroy plan lists and changes nothing; destroy turns the NAT off first, then app, then foundation
    world.cfn.nested.update({f"nested-{logical}": [] for logical in ("DataStack", "NetworkStack", "AppStack")})
    plan, out = destroy(world, "plan")
    assert not plan.executed
    assert world.events == []
    assert "NAT gateways live (would be turned off and awaited): 1" in out.text
    result, _ = destroy(world, "destroy")
    assert result.executed
    assert world.events == ["nat_off", "delete_stack:app", "delete_stack:foundation"]
    assert nat.live == 0
    assert world.cfn.status[world.app] is None and world.cfn.status[world.foundation] is None
