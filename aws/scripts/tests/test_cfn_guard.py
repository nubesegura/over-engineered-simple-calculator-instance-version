"""Change set guard: the closed allow-list and the protected network types."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import cfn_guard
from fakes import client_error
from support import REAL_AWS

STACK = "AWS::CloudFormation::Stack"
QUEUE = "AWS::SQS::Queue"


def change(action: str, logical: str, rtype: str, replacement: str | None = "False", child: str | None = None) -> Any:
    detail: dict[str, Any] = {"Action": action, "LogicalResourceId": logical, "ResourceType": rtype}
    if replacement is not None:
        detail["Replacement"] = replacement
    if child:
        detail["ChangeSetId"] = child
    return {"Type": "Resource", "ResourceChange": detail}


class GuardCfn:
    """Change sets by name (or id); every call is recorded."""

    def __init__(self) -> None:
        self.sets: dict[str, dict[str, Any]] = {}
        self.deleted: list[dict[str, Any]] = []
        self.delete_error: str | None = None
        self.pages: dict[str, list[list[Any]]] = {}

    def add(self, name: str, changes: list[Any], status: str = "CREATE_COMPLETE") -> None:
        self.sets[name] = {"Status": status, "Changes": changes}

    def describe_change_set(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["ChangeSetName"]
        if name not in self.sets:
            raise client_error("ChangeSetNotFound", operation="DescribeChangeSet")
        data = self.sets[name]
        pages = self.pages.get(name)
        if pages:
            index = int(kwargs.get("NextToken", 0))
            page: dict[str, Any] = {"Status": data["Status"], "Changes": pages[index]}
            if index + 1 < len(pages):
                page["NextToken"] = str(index + 1)
            return page
        return dict(data)

    def delete_change_set(self, **kwargs: Any) -> dict[str, Any]:
        self.deleted.append(kwargs)
        if self.delete_error:
            raise client_error(self.delete_error, operation="DeleteChangeSet")
        return {}


def check(cfn: GuardCfn, allowlist: cfn_guard.AllowList | None = None) -> list[dict[str, Any]]:
    return cfn_guard.check_root_change_set(cfn, "root-stack", "root-set", sleep=lambda _: None, allowlist=allowlist)


def refused(cfn: GuardCfn, allowlist: cfn_guard.AllowList | None = None) -> list[str]:
    with pytest.raises(cfn_guard.GuardRefusedError) as raised:
        check(cfn, allowlist)
    return raised.value.violations


def nested(cfn: GuardCfn, children: dict[str, list[Any]]) -> None:
    cfn.add("root-set", [change("Modify", logical, STACK, "False", child=f"child-{logical}") for logical in children])
    for logical, changes in children.items():
        cfn.add(f"child-{logical}", changes)


def write_allowlist(path: Path, replacements: list[dict[str, Any]], protected: list[str] | None = None) -> Path:
    protected = protected or ["AWS::EC2::VPC", "AWS::EC2::Subnet", "AWS::EC2::SecurityGroup"]
    path.write_text(json.dumps({"protectedTypes": protected, "replacements": replacements}), encoding="utf-8")
    return path


def test_the_versioned_allow_list_is_valid_and_closed() -> None:
    allowlist = cfn_guard.load_allowlist(REAL_AWS / "scripts" / "guard_allowlist.json")
    assert allowlist.replacements == ()


def test_adds_and_in_place_modifications_pass() -> None:
    cfn = GuardCfn()
    nested(cfn, {"NetworkStack": [change("Add", "NewThing", QUEUE), change("Modify", "Vpc", "AWS::EC2::VPC")]})
    assert len(check(cfn)) == 1
    assert cfn.deleted == []


@pytest.mark.parametrize("rtype", ["AWS::EC2::VPC", "AWS::EC2::Subnet", "AWS::EC2::SecurityGroup"])
@pytest.mark.parametrize(("action", "replacement"), [("Remove", None), ("Modify", "True"), ("Modify", "Conditional")])
def test_the_network_is_never_removed_or_replaced(rtype: str, action: str, replacement: str | None) -> None:
    cfn = GuardCfn()
    nested(cfn, {"NetworkStack": [change(action, "SomeNetworkThing", rtype, replacement)]})
    violations = refused(cfn)
    assert len(violations) == 1
    assert "protected resource" in violations[0]
    assert "NetworkStack/SomeNetworkThing" in violations[0]
    assert cfn.deleted == [{"ChangeSetName": "root-set", "StackName": "root-stack"}]


@pytest.mark.parametrize(
    ("action", "replacement"),
    [
        ("Remove", None),
        ("Import", None),
        ("Dynamic", None),
        ("Modify", "Conditional"),
        ("Modify", "True"),
        ("Modify", None),
    ],
)
def test_everything_else_is_refused(action: str, replacement: str | None) -> None:
    cfn = GuardCfn()
    nested(cfn, {"DataStack": [change(action, "Thing", QUEUE, replacement)]})
    assert len(refused(cfn)) == 1


def test_a_refused_replacement_names_its_causes() -> None:
    cfn = GuardCfn()
    entry = change("Modify", "Thing", QUEUE, "True")
    entry["ResourceChange"]["Details"] = [
        {
            "Target": {"Attribute": "Properties", "Name": "QueueName", "RequiresRecreation": "Always"},
            "Evaluation": "Static",
        }
    ]
    nested(cfn, {"DataStack": [entry]})
    assert "QueueName" in refused(cfn)[0]


def test_an_entry_of_the_allow_list_lets_one_replacement_pass_in_its_scope(tmp_path: Path) -> None:
    allowlist = cfn_guard.load_allowlist(
        write_allowlist(tmp_path / "a.json", [{"type": QUEUE, "idPattern": "^Thing$", "scopePattern": "^DataStack$"}])
    )
    cfn = GuardCfn()
    nested(cfn, {"DataStack": [change("Modify", "Thing", QUEUE, "True")]})
    check(cfn, allowlist)
    other = GuardCfn()
    nested(other, {"NetworkStack": [change("Modify", "Thing", QUEUE, "True")]})
    assert refused(other, allowlist)
    removed = GuardCfn()
    nested(removed, {"DataStack": [change("Remove", "Thing", QUEUE, None)]})
    assert refused(removed, allowlist)


def test_an_allow_list_cannot_name_a_protected_type_or_change_the_protected_list(tmp_path: Path) -> None:
    with pytest.raises(cfn_guard.GuardRefusedError, match="protected type"):
        cfn_guard.load_allowlist(write_allowlist(tmp_path / "a.json", [{"type": "AWS::EC2::VPC", "idPattern": ".*"}]))
    with pytest.raises(cfn_guard.GuardRefusedError, match="changes the protected types"):
        cfn_guard.load_allowlist(write_allowlist(tmp_path / "b.json", [], protected=["AWS::EC2::VPC"]))


def test_an_unreadable_allow_list_refuses_the_change_set_and_deletes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("not json", encoding="utf-8")
    with pytest.raises(cfn_guard.GuardRefusedError, match="cannot be read"):
        cfn_guard.load_allowlist(broken)
    original = cfn_guard.load_allowlist
    monkeypatch.setattr(cfn_guard, "load_allowlist", lambda: original(broken))
    cfn = GuardCfn()
    cfn.add("root-set", [])
    assert "cannot be read" in refused(cfn)[0]
    assert cfn.deleted


def test_a_nested_stack_change_without_a_change_set_id_is_refused() -> None:
    cfn = GuardCfn()
    cfn.add("root-set", [change("Modify", "DataStack", STACK, "False")])
    assert "without ChangeSetId" in refused(cfn)[0]


def test_a_nested_stack_inside_a_nested_stack_is_refused() -> None:
    cfn = GuardCfn()
    nested(cfn, {"DataStack": [change("Add", "Inner", STACK, "False", child="x")]})
    assert "nested stack inside a nested stack" in refused(cfn)[0]


def test_a_describe_error_and_a_failed_status_refuse_and_delete() -> None:
    cfn = GuardCfn()
    assert "cannot describe the change set (ChangeSetNotFound)" in refused(cfn)[0]
    failed = GuardCfn()
    failed.add("root-set", [], status="FAILED")
    assert "status is FAILED" in refused(failed)[0]
    assert failed.deleted


def test_a_failed_deletion_is_reported_next_to_the_violation() -> None:
    cfn = GuardCfn()
    cfn.delete_error = "AccessDenied"
    nested(cfn, {"DataStack": [change("Remove", "Thing", QUEUE, None)]})
    assert any("could not be deleted (AccessDenied)" in v for v in refused(cfn))


def test_pages_are_read_and_a_pending_change_set_is_waited_for() -> None:
    cfn = GuardCfn()
    cfn.add("root-set", [], status="CREATE_COMPLETE")
    cfn.pages["root-set"] = [[change("Add", "A", QUEUE)], [change("Remove", "B", QUEUE, None)]]
    assert "Remove is not allowed: B" in refused(cfn)[0]
    waits: list[float] = []
    pending = GuardCfn()
    states = iter(["CREATE_PENDING", "CREATE_IN_PROGRESS", "CREATE_COMPLETE"])

    def describe(**kwargs: Any) -> dict[str, Any]:
        return {"Status": next(states), "Changes": []}

    pending.describe_change_set = describe  # type: ignore[method-assign]
    cfn_guard.check_root_change_set(pending, "s", "c", sleep=waits.append, allowlist=cfn_guard.EMPTY_ALLOWLIST)
    assert waits == [5, 5]


def test_too_many_pages_and_a_stuck_change_set_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    endless = GuardCfn()
    endless.describe_change_set = lambda **kw: {"Status": "CREATE_COMPLETE", "Changes": [], "NextToken": "x"}  # type: ignore[method-assign]
    with pytest.raises(cfn_guard.GuardRefusedError, match="too many pages"):
        cfn_guard.describe_all(endless, "c")
    stuck = GuardCfn()
    stuck.describe_change_set = lambda **kw: {"Status": "CREATE_PENDING"}  # type: ignore[method-assign]
    monkeypatch.setattr(cfn_guard, "TIMEOUT_SECONDS", 10)
    with pytest.raises(cfn_guard.GuardRefusedError, match="CREATE_PENDING"):
        cfn_guard.describe_all(stuck, "c", sleep=lambda _: None)


def test_an_entry_that_is_not_a_resource_change_is_refused() -> None:
    cfn = GuardCfn()
    cfn.add("root-set", [{"Type": "Other"}])
    assert "unexpected change entry" in refused(cfn)[0]
