"""Lifecycle hook completion (task 6.2), client stubbed."""

from typing import Any

import pytest
from botocore.exceptions import ClientError

from calculator_aws.adapters.outbound.autoscaling_lifecycle import (
    AutoScalingLifecycle,
    NoActiveLifecycleActionError,
)


def test_complete_sends_continue_for_the_hook_and_the_instance() -> None:
    calls: list[dict[str, Any]] = []

    class Client:
        def complete_lifecycle_action(self, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return {}

    AutoScalingLifecycle(Client(), "asg-x", "asgh-x").complete("i-123")

    assert calls == [
        {
            "AutoScalingGroupName": "asg-x",
            "LifecycleHookName": "asgh-x",
            "InstanceId": "i-123",
            "LifecycleActionResult": "CONTINUE",
        }
    ]


@pytest.mark.parametrize(
    ("code", "text", "expected"),
    [
        (
            "ValidationError",
            "No active Lifecycle Action found with instance ID i-1",
            NoActiveLifecycleActionError,
        ),
        ("ValidationError", "Hook not found", ClientError),
        ("AccessDenied", "not authorized", ClientError),
    ],
)
def test_only_the_missing_action_is_translated(
    code: str, text: str, expected: type[Exception]
) -> None:
    class Client:
        def complete_lifecycle_action(self, **kwargs: Any) -> dict[str, Any]:
            raise ClientError({"Error": {"Code": code, "Message": text}}, "CompleteLifecycleAction")

    with pytest.raises(expected):
        AutoScalingLifecycle(Client(), "asg-x", "asgh-x").complete("i-1")
