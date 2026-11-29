"""Lifecycle hook completion (task 6.2), client stubbed."""

from typing import Any

from calculator_aws.adapters.outbound.autoscaling_lifecycle import AutoScalingLifecycle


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
