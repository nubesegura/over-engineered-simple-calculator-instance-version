"""Completion of the termination lifecycle hook once the worker has drained."""

from typing import Any

from botocore.exceptions import ClientError

# Auto Scaling answers a generic validation error; only the message tells that no action is active.
VALIDATION_ERROR_CODES = frozenset({"ValidationError", "ValidationException"})
NO_ACTIVE_ACTION_MESSAGE = "No active Lifecycle Action"


class NoActiveLifecycleActionError(Exception):
    """No action to complete for the instance: not in the wait state yet, or already over."""


class AutoScalingLifecycle:
    def __init__(self, client: Any, group_name: str, hook_name: str) -> None:
        self._client = client
        self._group_name = group_name
        self._hook_name = hook_name

    def complete(self, instance_id: str) -> None:
        """Tell the group to go on with the termination (result `CONTINUE`)."""
        try:
            self._client.complete_lifecycle_action(
                AutoScalingGroupName=self._group_name,
                LifecycleHookName=self._hook_name,
                InstanceId=instance_id,
                LifecycleActionResult="CONTINUE",
            )
        except ClientError as error:
            details = error.response.get("Error", {})
            if details.get("Code") in VALIDATION_ERROR_CODES and NO_ACTIVE_ACTION_MESSAGE in str(
                details.get("Message", "")
            ):
                raise NoActiveLifecycleActionError from error
            raise
