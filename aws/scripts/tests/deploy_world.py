"""An in-memory account for the deploy tests: two root stacks with nested stacks, the NAT switch and SSM.

Every state-changing call appends a short label to `World.events`, so a test can assert the order of the run.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import bundle
import cfn_package
from fakes import FakeFactory, FakeSsm, client_error
from support import fake_outputs

STACK_TYPE = "AWS::CloudFormation::Stack"
BUCKET = "fake-artifacts-bucket-0001"
SHA = "ab" * 32


def stack_names(env: str) -> tuple[str, str]:
    return (f"stk-useast2-oecalc-instance-foundation-{env}", f"stk-useast2-oecalc-instance-app-{env}")


class FakeStackCfn:
    """Two root stacks with change sets, executions, outputs, nested stacks and stack policies."""

    def __init__(self, events: list[str], foundation: str, app: str) -> None:
        self.events = events
        self.foundation, self.app = foundation, app
        self.kinds = {foundation: "foundation", app: "app"}
        self.status: dict[str, str | None] = {foundation: None, app: None}
        self.outputs: dict[str, str] = fake_outputs()
        # kind -> list of (action, logical id, type, replacement) of the root change set; None = no changes
        self.changes: dict[str, list[tuple[str, str, str, str]] | None] = {
            "foundation": [("Add", "DataStack", STACK_TYPE, "False")],
            "app": [("Add", "AppStack", STACK_TYPE, "False")],
        }
        self.nested_changes = [("Add", "KeyProd", "AWS::KMS::Key", "False")]
        self.failed_reason = ""
        self.created: dict[str, dict[str, Any]] = {}
        self.pending: dict[str, str] = {}  # change set name -> stack
        self.policies: dict[str, str] = {}
        self.policy_error: dict[str, tuple[str, str]] = {}
        self.nested = {foundation: ["DataStack", "NetworkStack"], app: ["AppStack"]}
        self.nested_status: dict[str, list[str]] = {}  # nested stack id -> statuses returned in turn
        self.in_progress_polls = 1
        self._polls: dict[str, int] = {}
        self.final: dict[str, str] = {}
        self.exec_final: str | None = None
        self.change_set_error: str | None = None
        self.executed_set_error: str | None = None  # error of DescribeChangeSet on an executed change set
        self.executed: set[str] = set()
        self.updated: dict[str, int] = {}  # stack -> executions, reported as LastUpdatedTime

    def _kind(self, name: str) -> str:
        return self.kinds[name]

    def describe_stacks(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["StackName"]
        if name in self.nested_status:
            queue = self.nested_status[name]
            state = queue.pop(0) if len(queue) > 1 else queue[0]
            return {"Stacks": [{"StackName": name, "StackStatus": state}]}
        if name.startswith("nested-"):
            return {"Stacks": [{"StackName": name, "StackStatus": "UPDATE_COMPLETE"}]}
        if name not in self.status or self.status[name] is None:
            raise client_error("ValidationError", f"Stack with id {name} does not exist", "DescribeStacks")
        status = self.status[name]
        if status != "REVIEW_IN_PROGRESS" and name in self.final and str(status).endswith("_IN_PROGRESS"):
            if self._polls.get(name, 0) >= self.in_progress_polls:
                self.status[name] = status = self.final[name]
            else:
                self._polls[name] = self._polls.get(name, 0) + 1
        if status == "DELETE_COMPLETE":
            self.status[name] = None
            raise client_error("ValidationError", f"Stack with id {name} does not exist", "DescribeStacks")
        values = self.outputs if name == self.foundation else {}
        stack = {
            "StackName": name,
            "StackStatus": status,
            "LastUpdatedTime": self.updated.get(name, 0),
            "Outputs": [{"OutputKey": k, "OutputValue": v} for k, v in values.items()],
        }
        return {"Stacks": [stack]}

    def create_change_set(self, **kwargs: Any) -> dict[str, Any]:
        if self.change_set_error:
            raise client_error(self.change_set_error, operation="CreateChangeSet")
        name, stack = kwargs["ChangeSetName"], kwargs["StackName"]
        self.events.append(f"create_change_set:{self._kind(stack)}")
        self.created[stack] = kwargs
        self.pending[name] = stack
        if kwargs["ChangeSetType"] == "CREATE" and self.status[stack] is None:
            self.status[stack] = "REVIEW_IN_PROGRESS"
        return {}

    def describe_change_set(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["ChangeSetName"]
        if name.startswith("nested-set-"):
            return {"Status": "CREATE_COMPLETE", "Changes": [_change(*item) for item in self.nested_changes]}
        if name in self.executed and self.executed_set_error:
            raise client_error(self.executed_set_error, operation="DescribeChangeSet")
        stack = self.pending[name]
        changes = self.changes[self._kind(stack)]
        if changes is None:
            return {
                "Status": "FAILED",
                "StatusReason": self.failed_reason or "The submitted information didn't contain changes.",
            }
        entries = []
        for item in changes:
            entry = _change(*item)
            if item[2] == STACK_TYPE:
                entry["ResourceChange"]["ChangeSetId"] = f"nested-set-{item[1]}"
            entries.append(entry)
        return {"Status": "CREATE_COMPLETE", "Changes": entries}

    def delete_change_set(self, **kwargs: Any) -> dict[str, Any]:
        self.events.append(f"delete_change_set:{self._kind(kwargs['StackName'])}")
        return {}

    def execute_change_set(self, **kwargs: Any) -> dict[str, Any]:
        stack = kwargs["StackName"]
        self.events.append(f"execute:{self._kind(stack)}")
        self.executed.add(kwargs["ChangeSetName"])
        self.updated[stack] = self.updated.get(stack, 0) + 1
        created = self.status[stack] == "REVIEW_IN_PROGRESS"
        self.status[stack] = "CREATE_IN_PROGRESS" if created else "UPDATE_IN_PROGRESS"
        self.final[stack] = self.exec_final or ("CREATE_COMPLETE" if created else "UPDATE_COMPLETE")
        self._polls[stack] = 0
        return {}

    def delete_stack(self, **kwargs: Any) -> dict[str, Any]:
        stack = kwargs["StackName"]
        self.events.append(f"delete_stack:{self._kind(stack)}")
        self.status[stack] = "DELETE_IN_PROGRESS"
        self.final[stack] = "DELETE_COMPLETE"
        self._polls[stack] = 0
        return {}

    def list_stack_resources(self, **kwargs: Any) -> dict[str, Any]:
        stack = kwargs["StackName"]
        return {
            "StackResourceSummaries": [
                {"ResourceType": STACK_TYPE, "LogicalResourceId": logical, "PhysicalResourceId": f"nested-{logical}"}
                for logical in self.nested[stack]
            ]
        }

    def set_stack_policy(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["StackName"]
        if name in self.policy_error:
            code, message = self.policy_error[name]
            raise client_error(code, message, "SetStackPolicy")
        self.events.append(f"policy:{name.removeprefix('nested-')}")
        self.policies[name] = kwargs["StackPolicyBody"]
        return {}

    def get_stack_policy(self, **kwargs: Any) -> dict[str, Any]:
        body = self.policies.get(kwargs["StackName"])
        return {"StackPolicyBody": body} if body else {}


def _change(action: str, logical: str, rtype: str, replacement: str) -> dict[str, Any]:
    return {
        "Type": "Resource",
        "ResourceChange": {
            "Action": action,
            "LogicalResourceId": logical,
            "ResourceType": rtype,
            "Replacement": replacement,
        },
    }


class FakeLambdaClient:
    """The NAT switch function: answers with an outcome."""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.function_error: str | None = None
        self.payload: bytes = json.dumps({"action": "on", "outcome": "on"}).encode()
        self.error: str | None = None
        self.calls: list[dict[str, Any]] = []

    def invoke(self, **kwargs: Any) -> dict[str, Any]:
        self.events.append("nat_on")
        self.calls.append(kwargs)
        if self.error:
            raise client_error(self.error, operation="Invoke")
        response: dict[str, Any] = {"StatusCode": 200, "Payload": io.BytesIO(self.payload)}
        if self.function_error:
            response["FunctionError"] = self.function_error
        return response


class FakeEc2:
    """The default security group of the VPC, with the rules AWS creates it with."""

    def __init__(self, events: list[str] | None = None) -> None:
        self.events = events if events is not None else []
        self.rules = [{"SecurityGroupRuleId": f"sgr-{n}", "IsEgress": n == 2} for n in (1, 2)]

    def describe_security_groups(self, **kwargs: Any) -> dict[str, Any]:
        vpc = kwargs["Filters"][0]["Values"][0]
        return {"SecurityGroups": [{"GroupId": "sg-0fakedefault", "GroupName": "default", "VpcId": vpc}]}

    def describe_security_group_rules(self, **kwargs: Any) -> dict[str, Any]:
        return {"SecurityGroupRules": list(self.rules)}

    def revoke_security_group_ingress(self, **kwargs: Any) -> None:
        self.events.append("revoke")
        self.rules = [r for r in self.rules if r["SecurityGroupRuleId"] not in kwargs["SecurityGroupRuleIds"]]

    revoke_security_group_egress = revoke_security_group_ingress

    def create_tags(self, **kwargs: Any) -> None:
        self.tags = {tag["Key"]: tag["Value"] for tag in kwargs["Tags"]}


class World:
    """All the fakes of one deploy, the ordered event log and the injected collaborators."""

    def __init__(self, tmp_path: Path, env: str = "dev") -> None:
        self.env = env
        self.events: list[str] = []
        self.foundation, self.app = stack_names(env)
        self.cfn = FakeStackCfn(self.events, self.foundation, self.app)
        if env == "prod":
            self.cfn.outputs["NatGatewayId"] = "nat-0fake00000001"
            self.cfn.outputs["SwitchFunctionName"] = "none"
        else:
            self.cfn.outputs["SwitchFunctionName"] = "fnc-useast2-oecalc-instance-natswitch-dev"
        self.lam = FakeLambdaClient(self.events)
        self.ssm = FakeSsm()
        self.ec2 = FakeEc2(self.events)
        self.guard_refusal: str | None = None
        self.tmp_path = tmp_path
        self.sleeps: list[float] = []
        self.packaged: list[str] = []
        self.bundle_calls: list[str] = []
        self.factory = FakeFactory(
            cloudformation=self.cfn, s3=object(), ssm=self.ssm, ec2=self.ec2, **{"lambda": self.lam}
        )

    # collaborators injected into deploy() ------------------------------------------------------
    def packager(self, env: str, root: str, **kwargs: Any) -> cfn_package.PackageResult:
        self.events.append(f"package:{root}")
        path = self.tmp_path / f"packaged-{root}.yaml"
        path.write_text("Resources: {}\n", encoding="utf-8")
        kwargs["masker"].mask(BUCKET, always=True)
        return cfn_package.PackageResult(path, BUCKET)

    def verifier(self, cfn: Any, s3: Any, **kwargs: Any) -> None:
        self.events.append(f"verify:{self.cfn.kinds[kwargs['stack_name']]}")

    def guard(self, cfn: Any, *, stack_name: str, change_set_name: str) -> None:
        self.events.append(f"guard:{self.cfn.kinds[stack_name]}")
        if self.guard_refusal:
            from cfn_deploy import GuardRefusalError

            raise GuardRefusalError(self.guard_refusal)

    def bundle_step(self) -> bundle.Bundle:
        self.events.append("bundle")
        return bundle.Bundle(
            key=f"over-engineered-simple-calculator-instance-version/{self.env}/0123abc.tar.gz",
            sha256=SHA,
            file=self.tmp_path / "bundle.tar.gz",
        )

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
