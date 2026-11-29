"""Completion of the termination lifecycle hook once the worker has drained."""

from typing import Any


class AutoScalingLifecycle:
    def __init__(self, client: Any, group_name: str, hook_name: str) -> None:
        self._client = client
        self._group_name = group_name
        self._hook_name = hook_name

    def complete(self, instance_id: str) -> None:
        """Tell the group to go on with the termination (result `CONTINUE`)."""
        self._client.complete_lifecycle_action(
            AutoScalingGroupName=self._group_name,
            LifecycleHookName=self._hook_name,
            InstanceId=instance_id,
            LifecycleActionResult="CONTINUE",
        )
