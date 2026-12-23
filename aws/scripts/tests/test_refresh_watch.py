"""Server replacement of the Terraform path: refusals, the 15-minute limit, the return and what is printed."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import EndpointConnectionError, NoCredentialsError

import refresh_watch
from fakes import FakeFactory, Output, client_error

GROUP = "asg-useast2-oecalc-instance-dev"
TEMPLATE = "lt-0fake00000000001"
ARGS = ["--group", GROUP, "--launch-template-id", TEMPLATE, "--latest-version", "4"]


class Autoscaling:
    """One group and one refresh. `script` holds what each poll answers (a status or an error); the last repeats."""

    def __init__(self, *script: str | Exception) -> None:
        self.script = list(script) or ["Successful"]
        self.version, self.desired, self.maximum, self.exists = "3", 1, 2, True
        self.template = TEMPLATE
        self.history: list[str] = ["Successful"]
        self.started: list[dict[str, Any]] = []
        self.rollbacks = 0
        self.watched: list[Any] = []
        self.rolled_back: dict[str, Any] = {}
        self.rollback_errors: list[Exception] = []
        self.after_rollback: list[str | Exception] = ["RollbackInProgress", "RollbackSuccessful"]
        self.errors: dict[str, Exception] = {}

    def _fail(self, operation: str) -> None:
        if operation in self.errors:
            raise self.errors[operation]

    def describe_auto_scaling_groups(self, **kwargs: Any) -> dict[str, Any]:
        self._fail("describe_group")
        group = {
            "LaunchTemplate": {"LaunchTemplateId": self.template, "Version": self.version},
            "DesiredCapacity": self.desired,
            "MaxSize": self.maximum,
        }
        return {"AutoScalingGroups": [group] if self.exists else []}

    def describe_instance_refreshes(self, **kwargs: Any) -> dict[str, Any]:
        if "InstanceRefreshIds" not in kwargs:
            self._fail("list")
            return {"InstanceRefreshes": [{"Status": status} for status in self.history]}
        self.watched = kwargs["InstanceRefreshIds"]
        answer = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(answer, Exception):
            raise answer
        if not answer:
            return {"InstanceRefreshes": []}
        if answer == "Successful":
            self.version = "4"
        return {"InstanceRefreshes": [{"Status": answer, "StatusReason": "i-0fake0000000001 is unhealthy"}]}

    def start_instance_refresh(self, **kwargs: Any) -> dict[str, Any]:
        self._fail("start")
        self.started.append(kwargs)
        return {"InstanceRefreshId": "0fake-refresh-id"}

    def rollback_instance_refresh(self, **kwargs: Any) -> dict[str, Any]:
        self.rollbacks += 1
        self.rolled_back = kwargs
        if self.rollback_errors:
            raise self.rollback_errors.pop(0)
        self.script = list(self.after_rollback)
        return {}


class World:
    def __init__(self, *script: str | Exception) -> None:
        self.asg = Autoscaling(*script)
        self.out = Output()
        self.now = 0.0
        self.sleeps: list[float] = []
        self.tick = True

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds if self.tick else 0

    def main(self, *extra: str, args: list[str] | None = None) -> int:
        return refresh_watch.main(
            [*(ARGS if args is None else args), *extra],
            factory=FakeFactory(autoscaling=self.asg),
            sleep=self.sleep,
            clock=lambda: self.now,
            emit=self.out,
            environ={},
        )


def test_equal_versions_is_nothing_to_do() -> None:
    world = World()
    world.asg.version, world.asg.desired = "4", 2
    assert world.main() == 0
    assert not world.asg.started
    assert "nothing to do" in world.out.text


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"desired": 2}, "maximum size"),
        ({"history": ["InProgress", "Successful"]}, "rollback-instance-refresh"),
        ({"history": ["SomethingNew"]}, "refresh is active"),
        ({"history": ["Baking"]}, "refresh is active"),
        ({"history": ["Cancelling"]}, "refresh is active"),
        ({"template": "lt-0fake00000000002"}, "launch template"),
        ({"exists": False}, "does not exist"),
    ],
)
def test_refusals_start_nothing(change: dict[str, Any], message: str) -> None:
    world = World()
    vars(world.asg).update(change)
    assert world.main() == 1
    assert not world.asg.started
    assert message in world.out.text


def test_success_starts_with_the_desired_configuration() -> None:
    world = World("Pending", "InProgress", "Successful")
    assert world.main() == 0
    assert world.asg.started == [
        {
            "AutoScalingGroupName": GROUP,
            "Strategy": "Rolling",
            "DesiredConfiguration": {"LaunchTemplate": {"LaunchTemplateId": TEMPLATE, "Version": "4"}},
            "Preferences": {
                "MinHealthyPercentage": 100,
                "MaxHealthyPercentage": 100,
                "SkipMatching": True,
                "AutoRollback": True,
            },
        }
    ]
    assert world.sleeps == [15, 15] and world.asg.rollbacks == 0
    assert world.asg.watched == ["0fake-refresh-id"]
    assert "group version 4, latest version 4" in world.out.text


def test_success_with_the_group_on_the_old_version_is_red() -> None:
    world = World("Successful")
    world.asg.describe_instance_refreshes = lambda **_: {"InstanceRefreshes": [{"Status": "Successful"}]}  # type: ignore[method-assign]
    world.asg.history = []
    assert world.main() == 1


@pytest.mark.parametrize(
    "script", [("InProgress", "RollbackInProgress", "RollbackSuccessful"), ("InProgress", "Failed")]
)
def test_failure_is_followed_to_the_end(script: tuple[str, ...]) -> None:
    world = World(*script)
    assert world.main() == 1
    assert world.asg.rollbacks == 0
    assert f"ended: {script[-1]}" in world.out.text
    assert ("needs the owner" in world.out.text) == (script[-1] == "Failed")
    assert "group version 3, latest version 4" in world.out.text


def test_limit_of_15_minutes_rolls_back_and_waits() -> None:
    world = World("InProgress")
    assert world.main() == 1
    assert world.asg.rollbacks == 1
    assert world.asg.rolled_back == {"AutoScalingGroupName": GROUP}
    assert sum(world.sleeps) == 900 + 30
    assert "ended: RollbackSuccessful" in world.out.text


@pytest.mark.parametrize("end", ["RollbackFailed", "Cancelled", "RollbackInProgress"])
def test_a_return_that_does_not_succeed_asks_for_the_owner(end: str) -> None:
    world = World("InProgress")
    world.asg.after_rollback = [end]
    assert world.main() == 1
    assert "needs the owner" in world.out.text
    assert sum(world.sleeps) <= 1800


def test_refresh_that_just_ended_when_the_rollback_is_asked() -> None:
    world = World(*["InProgress"] * 61, "Successful")
    world.asg.rollback_errors = [client_error("ActiveInstanceRefreshNotFound")]
    assert world.main() == 0
    assert world.asg.rollbacks == 1


def test_throttled_poll_and_rollback_are_tried_again() -> None:
    throttled = client_error("Throttling")
    world = World(throttled, EndpointConnectionError(endpoint_url="https://fake"), "InProgress")
    world.asg.rollback_errors = [client_error("Throttling")]
    assert world.main() == 1
    assert world.asg.rollbacks == 2
    assert "ended: RollbackSuccessful" in world.out.text


def test_empty_answer_is_polled_again() -> None:
    world = World("", "Successful")
    assert world.main() == 0
    assert world.sleeps == [15] and world.asg.rollbacks == 0


def test_empty_answers_until_the_limit_end_in_rollback() -> None:
    world = World("")
    assert world.main() == 1
    assert world.asg.rollbacks == 1
    assert "ended: RollbackSuccessful" in world.out.text


def test_loop_ends_by_the_clock_when_the_rollback_is_never_accepted() -> None:
    world = World("InProgress")
    world.asg.rollback_errors = [client_error("Throttling")] * 200
    world.sleep = lambda seconds: setattr(world, "now", world.now + 10 * seconds)  # type: ignore[method-assign]
    assert world.main() == 1
    assert world.now <= 1800 + 150
    assert "needs the owner" in world.out.text


def test_loops_are_bounded_when_the_clock_does_not_advance() -> None:
    world = World("InProgress")
    world.tick = False
    world.asg.after_rollback = ["RollbackInProgress"]
    assert world.main() == 1
    assert len(world.sleeps) <= 2 * refresh_watch.MAX_POLLS


@pytest.mark.parametrize("operation", ["describe_group", "list", "start", "poll"])
def test_access_errors_are_exit_2_without_the_message(operation: str) -> None:
    denied = client_error("AccessDenied", "arn:aws:iam::123456789012:role/fake is not authorized")
    world = World(denied if operation == "poll" else "Successful")
    world.asg.errors[operation] = denied
    assert world.main() == 2
    assert "AccessDenied" in world.out.text
    assert "123456789012" not in world.out.text and "arn:aws" not in world.out.text
    # once the start was asked, the refresh may be running: the runbook is printed
    assert ("rollback-instance-refresh" in world.out.text) == (operation in ("start", "poll"))


def test_missing_credentials_are_not_retried() -> None:
    world = World(NoCredentialsError())
    assert world.main() == 2
    assert not world.sleeps


def test_output_and_summary_hold_no_identifier(tmp_path: Path) -> None:
    world = World("InProgress", "RollbackInProgress", "RollbackSuccessful")
    summary = tmp_path / "summary.md"
    refresh_watch.main(
        ARGS,
        factory=FakeFactory(autoscaling=world.asg),
        sleep=world.sleep,
        clock=lambda: world.now,
        emit=world.out,
        environ={"GITHUB_STEP_SUMMARY": str(summary)},
    )
    text = world.out.text + summary.read_text(encoding="utf-8")
    assert "latest version 4" in summary.read_text(encoding="utf-8")
    assert not any(value in text for value in (TEMPLATE, "0fake-refresh-id", "i-0fake", "arn:aws"))


def test_check_mode() -> None:
    world = World()
    check = ["--check", "--group", GROUP]
    assert world.main(args=check) == 0
    world.asg.exists = False
    assert world.main(args=check) == 0
    assert "does not exist yet" in world.out.text
    world.asg.exists, world.asg.history = True, ["RollbackInProgress"]
    assert world.main(args=check) == 1
    assert f"describe-instance-refreshes --auto-scaling-group-name {GROUP}" in world.out.text
    assert not world.asg.started


def test_replacement_needs_the_template_and_a_numeric_version() -> None:
    world = World()
    assert world.main(args=["--group", GROUP]) == 1
    assert world.main(args=[*ARGS[:-1], "$Latest"]) == 1
    assert not world.asg.started
