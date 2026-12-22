"""Change set guard of a root stack and its nested stacks (spec 004 R6, ADR 0008).

The root change set and every nested change set it points to follow one rule, all read-only until a
change set is refused (then it is deleted): `Add` is allowed; `Modify` only with `Replacement`
False; `Remove`, `Import`, `Dynamic`, `Conditional` or `True` replacement, a missing `Replacement`,
an unknown action, a nested stack change without `ChangeSetId`, a describe error and a nested change
set below a nested one refuse the whole root change set.

The only exceptions are in the closed, versioned allow-list `guard_allowlist.json`, each limited to one
resource type, a logical id pattern and optionally one nested stack:

- `replacements`: a `Modify` with `Replacement` True. It is empty today.
- `conditionalReplacements`: a `Modify` with `Replacement` Conditional whose only possible cause is one named
  property: at least one detail may recreate, and every detail whose `RequiresRecreation` is not `Never` is that
  property with `Conditionally`.
- `propagatedReplacements`: a `Modify` with `Replacement` Conditional that only follows from a resource accepted by
  `conditionalReplacements` in the same change set: every detail that may recreate is the named property with
  `Always`, evaluated `Dynamic`, from a `ResourceReference` to that resource (`causedBy`).

A VPC, a subnet or a security group is never removed or replaced, and no allow-list entry can change that: a
list that names a protected type is itself refused.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from iac_common import error_code

STACK_TYPE = "AWS::CloudFormation::Stack"
POLL_SECONDS = 5
TIMEOUT_SECONDS = 10 * 60
SETTLED = "CREATE_COMPLETE"
PENDING = ("CREATE_PENDING", "CREATE_IN_PROGRESS")
MAX_PAGES = 200
ALLOWLIST_FILE = Path(__file__).resolve().parent / "guard_allowlist.json"
PROTECTED_TYPES = frozenset({"AWS::EC2::VPC", "AWS::EC2::Subnet", "AWS::EC2::SecurityGroup"})


class GuardRefusedError(Exception):
    """The change set was refused; `violations` lists what is wrong, one entry per change."""

    def __init__(self, violations: list[str]) -> None:
        super().__init__("; ".join(violations))
        self.violations = violations


@dataclass(frozen=True)
class _Rule:
    type: str
    pattern: re.Pattern[str]
    scope: re.Pattern[str] | None = None
    property: str | None = None
    caused_by: str | None = None

    def matches(self, detail: dict[str, Any], scope: str = "") -> bool:
        if detail.get("ResourceType") != self.type or not self.pattern.match(str(detail.get("LogicalResourceId"))):
            return False
        return self.scope is None or bool(self.scope.match(scope))


@dataclass(frozen=True)
class AllowList:
    """The closed allow-list: the replacements that may pass."""

    replacements: tuple[_Rule, ...]
    conditional: tuple[_Rule, ...] = ()
    propagated: tuple[_Rule, ...] = ()


EMPTY_ALLOWLIST = AllowList(())


def _load_rule(entry: dict[str, Any], property_name: str | None = None, caused_by: str | None = None) -> _Rule:
    scope = entry.get("scopePattern")
    return _Rule(
        str(entry["type"]),
        re.compile(entry["idPattern"]),
        re.compile(scope) if scope is not None else None,
        property_name,
        caused_by,
    )


def load_allowlist(path: Path = ALLOWLIST_FILE) -> AllowList:
    """Read the allow-list data file; a malformed file or a protected type raises GuardRefusedError."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        protected = {str(item) for item in data["protectedTypes"]}
        rules = tuple(_load_rule(r) for r in data["replacements"])
        conditional = tuple(_load_rule(r, str(r["property"])) for r in data["conditionalReplacements"])
        propagated = tuple(
            _load_rule(r, str(r["property"]), str(r["causedBy"])) for r in data["propagatedReplacements"]
        )
    except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
        raise GuardRefusedError([f"the guard allow-list cannot be read ({type(exc).__name__})"]) from exc
    if protected != PROTECTED_TYPES:
        raise GuardRefusedError(["the guard allow-list changes the protected types"])
    if any(rule.type in PROTECTED_TYPES for rule in rules + conditional + propagated):
        raise GuardRefusedError(["the guard allow-list names a protected type"])
    return AllowList(rules, conditional, propagated)


def _label(change: dict[str, Any], scope: str) -> str:
    detail = change["ResourceChange"]
    prefix = f"{scope}/" if scope else ""
    return f"{prefix}{detail.get('LogicalResourceId')} ({detail.get('ResourceType')})"


def _entry(change: dict[str, Any]) -> dict[str, Any] | None:
    detail = change.get("ResourceChange")
    return detail if change.get("Type") == "Resource" and isinstance(detail, dict) else None


def _causes(detail: dict[str, Any]) -> str:
    """Names only (property, evaluation, source, causing entity): why a change set marks a replacement."""
    parts: list[str] = []
    for item in detail.get("Details") or []:
        target = item.get("Target") or {}
        parts.append(
            "/".join(
                str(value)
                for value in (
                    target.get("Attribute"),
                    target.get("Name"),
                    f"recreate={target.get('RequiresRecreation')}",
                    f"eval={item.get('Evaluation')}",
                    item.get("ChangeSource"),
                    item.get("CausingEntity"),
                )
                if value
            )
        )
    return f" [causes: {'; '.join(parts)}]" if parts else ""


def _allowed(rules: tuple[_Rule, ...], detail: dict[str, Any], scope: str = "") -> bool:
    return any(rule.matches(detail, scope) for rule in rules)


def _recreating(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """The details of a change that may recreate the resource."""
    return [
        item for item in detail.get("Details") or [] if (item.get("Target") or {}).get("RequiresRecreation") != "Never"
    ]


def _targets(item: dict[str, Any], property_name: str | None, recreation: str) -> bool:
    target = item.get("Target") or {}
    found = (target.get("Attribute"), target.get("Name"), target.get("RequiresRecreation"))
    return found == ("Properties", property_name, recreation)


def _conditional_allowed(rules: tuple[_Rule, ...], detail: dict[str, Any], scope: str) -> bool:
    """True when the only thing that may recreate the resource is the property of a matching entry."""
    recreating = _recreating(detail)
    return bool(recreating) and any(
        rule.matches(detail, scope) and all(_targets(item, rule.property, "Conditionally") for item in recreating)
        for rule in rules
    )


def _follows(rule: _Rule, item: dict[str, Any]) -> bool:
    found = (item.get("Evaluation"), item.get("ChangeSource"), item.get("CausingEntity"))
    return found == ("Dynamic", "ResourceReference", rule.caused_by) and _targets(item, rule.property, "Always")


def _propagated_allowed(allowlist: AllowList, detail: dict[str, Any], scope: str, accepted: frozenset[str]) -> bool:
    """True when the only thing that may recreate the resource is a reference to an accepted resource."""
    recreating = _recreating(detail)
    return bool(recreating) and any(
        rule.matches(detail, scope) and rule.caused_by in accepted and all(_follows(rule, item) for item in recreating)
        for rule in allowlist.propagated
    )


def _accepted_causes(allowlist: AllowList, changes: list[dict[str, Any]], scope: str) -> frozenset[str]:
    """Logical ids of one change set whose conditional replacement the list accepts."""
    return frozenset(
        str(detail.get("LogicalResourceId"))
        for detail in map(_entry, changes)
        if detail is not None
        and detail.get("Action") == "Modify"
        and detail.get("Replacement") == "Conditional"
        and _conditional_allowed(allowlist.conditional, detail, scope)
    )


def _replacement_allowed(allowlist: AllowList, detail: dict[str, Any], scope: str, accepted: frozenset[str]) -> bool:
    replacement = detail.get("Replacement")
    if replacement == "True":
        return _allowed(allowlist.replacements, detail, scope)
    return replacement == "Conditional" and (
        _conditional_allowed(allowlist.conditional, detail, scope)
        or _propagated_allowed(allowlist, detail, scope, accepted)
    )


def resource_violations(
    changes: list[dict[str, Any]], scope: str = "", allowlist: AllowList = EMPTY_ALLOWLIST
) -> list[str]:
    """The rule on one list of changes (no nested stack handling), with the allow-list."""
    violations: list[str] = []
    accepted = _accepted_causes(allowlist, changes, scope)
    for change in changes:
        detail = _entry(change)
        if detail is None:
            violations.append(f"unexpected change entry in {scope or 'the change set'}")
            continue
        action, label = detail.get("Action"), _label(change, scope)
        if action == "Add":
            continue
        if detail.get("ResourceType") in PROTECTED_TYPES and (
            action != "Modify" or detail.get("Replacement") != "False"
        ):
            violations.append(
                f"protected resource (L7), {action} with Replacement={detail.get('Replacement')}: {label}"
            )
            continue
        if action == "Modify":
            if detail.get("Replacement") != "False" and not _replacement_allowed(allowlist, detail, scope, accepted):
                violations.append(f"Modify with Replacement={detail.get('Replacement')}: {label}{_causes(detail)}")
            continue
        violations.append(f"{action} is not allowed: {label}")
    return violations


def describe_all(
    cfn: Any,
    change_set: str,
    stack: str | None = None,
    sleep: Callable[[float], None] | None = None,
) -> list[dict[str, Any]]:
    """Every change of a change set (all pages), once its status is CREATE_COMPLETE."""
    pause = sleep or time.sleep
    waited = 0
    while True:
        first = _describe(cfn, change_set, stack, None)
        status = first.get("Status")
        if status == SETTLED:
            break
        if status not in PENDING or waited >= TIMEOUT_SECONDS:
            raise GuardRefusedError([f"change set status is {status}, expected {SETTLED}"])
        pause(POLL_SECONDS)
        waited += POLL_SECONDS
    changes = list(first.get("Changes", []))
    token = first.get("NextToken")
    pages = 1
    while token:
        pages += 1
        if pages > MAX_PAGES:
            raise GuardRefusedError(["change set has too many pages"])
        page = _describe(cfn, change_set, stack, token)
        changes.extend(page.get("Changes", []))
        token = page.get("NextToken")
    return changes


def _describe(cfn: Any, change_set: str, stack: str | None, token: str | None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"ChangeSetName": change_set}
    if stack:
        arguments["StackName"] = stack
    if token:
        arguments["NextToken"] = token
    try:
        return dict(cfn.describe_change_set(**arguments))
    except (ClientError, BotoCoreError) as exc:
        label = error_code(exc) if isinstance(exc, ClientError) else type(exc).__name__
        raise GuardRefusedError([f"cannot describe the change set ({label})"]) from exc


def nested_violations(
    cfn: Any,
    root_changes: list[dict[str, Any]],
    sleep: Callable[[float], None] | None = None,
    allowlist: AllowList = EMPTY_ALLOWLIST,
) -> list[str]:
    """The rule on the root changes and on every nested change set they point to."""
    violations = resource_violations(root_changes, allowlist=allowlist)
    for change in root_changes:
        if not _is_followed(change):
            continue
        detail = change["ResourceChange"]
        logical = str(detail.get("LogicalResourceId"))
        child_id = detail.get("ChangeSetId")
        if not child_id:
            violations.append(f"nested stack change without ChangeSetId: {logical}")
            continue
        try:
            child = describe_all(cfn, str(child_id), None, sleep)
        except GuardRefusedError as exc:
            violations += [f"{logical}: {v}" for v in exc.violations]
            continue
        violations += resource_violations(child, scope=logical, allowlist=allowlist)
        violations += [
            f"a nested stack inside a nested stack is not supported: {_label(c, logical)}"
            for c in child
            if _is_followed(c)
        ]
    return violations


def _is_stack(change: dict[str, Any]) -> bool:
    detail = _entry(change)
    return detail is not None and detail.get("ResourceType") == STACK_TYPE


def _is_followed(change: dict[str, Any]) -> bool:
    """A nested stack change whose own change set must be read (Add or Modify)."""
    return _is_stack(change) and change["ResourceChange"].get("Action") in ("Add", "Modify")


def delete_change_set(cfn: Any, stack: str, change_set: str) -> str | None:
    """Delete a refused change set; returns a note when the deletion itself failed."""
    try:
        cfn.delete_change_set(ChangeSetName=change_set, StackName=stack)
    except (ClientError, BotoCoreError) as exc:
        label = error_code(exc) if isinstance(exc, ClientError) else type(exc).__name__
        return f"the change set could not be deleted ({label}); delete it by hand"
    return None


def _refuse(cfn: Any, stack: str, change_set: str, violations: list[str]) -> GuardRefusedError:
    note = delete_change_set(cfn, stack, change_set)
    return GuardRefusedError([*violations, note] if note else violations)


def check_root_change_set(
    cfn: Any,
    stack: str,
    change_set: str,
    sleep: Callable[[float], None] | None = None,
    allowlist: AllowList | None = None,
) -> list[dict[str, Any]]:
    """Returns the root changes, or deletes the root change set and raises GuardRefusedError."""
    try:
        rules = load_allowlist() if allowlist is None else allowlist
        changes = describe_all(cfn, change_set, stack, sleep)
        violations = nested_violations(cfn, changes, sleep, rules)
    except GuardRefusedError as exc:
        raise _refuse(cfn, stack, change_set, exc.violations) from exc
    if violations:
        raise _refuse(cfn, stack, change_set, violations)
    return changes
