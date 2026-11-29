"""Dev NAT switch function (ADR 0007).

Creates or deletes the NAT gateway of the dev network and the default route of the private
route table. It also serves as the custom resource of the network stack. Only boto3 and the
standard library are used; boto3 is provided by the Lambda runtime.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

PHYSICAL_RESOURCE_ID = "natswitch-nat-gateway"
DEFAULT_CIDR = "0.0.0.0/0"
ACTIVE_STATES = ("pending", "available")
LIVE_STATES = ("pending", "available", "deleting")
EXPECTED_RESOURCE_TYPE = "Custom::NatSwitch"
POLL_INTERVAL_SECONDS = 10.0
MAX_POLLS = 70
RESPONSE_TIMEOUT_SECONDS = 10
# A custom resource event that starts with less than this is answered FAILED at once.
MIN_START_SECONDS = 30.0
# Worst case of one boto call: every attempt hits both timeouts, plus a backoff allowance.
CONNECT_TIMEOUT_SECONDS = 3
READ_TIMEOUT_SECONDS = 5
MAX_ATTEMPTS = 2
BACKOFF_ALLOWANCE_SECONDS = 2.0
WORST_CALL_SECONDS = MAX_ATTEMPTS * (CONNECT_TIMEOUT_SECONDS + READ_TIMEOUT_SECONDS) + (
    BACKOFF_ALLOWANCE_SECONDS
)
# After the last wait check the function may still need one poll call, the route work
# (describe, create, replace) and the response PUT; all of it must end before the timeout.
CALLS_AFTER_LAST_WAIT = 4
WAIT_RESERVE_SECONDS = CALLS_AFTER_LAST_WAIT * WORST_CALL_SECONDS + RESPONSE_TIMEOUT_SECONDS + 10.0
MAX_REASON_LENGTH = 500
ACTIONS = ("on", "off", "check")

_STACK_MISSING_CODE = "ValidationError"
_ROUTE_EXISTS_CODE = "RouteAlreadyExists"
_ROUTE_MISSING_CODE = "InvalidRoute.NotFound"

_BOTO_CONFIG = Config(
    connect_timeout=CONNECT_TIMEOUT_SECONDS,
    read_timeout=READ_TIMEOUT_SECONDS,
    retries={"total_max_attempts": MAX_ATTEMPTS, "mode": "standard"},
)


class SwitchError(Exception):
    """An action of the switch failed."""


class ConfigurationError(SwitchError):
    """A required environment variable is missing."""


class RecoveredError(SwitchError):
    """The 08:15 check found the outbound path down and ran `on`; the failure is deliberate."""


class WaitError(SwitchError):
    """A wait ended without reaching its target state."""


class ResponseDeliveryError(SwitchError):
    """The custom resource response could not be delivered."""


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "level": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            entry.update(fields)
        return json.dumps(entry, default=str)


def _build_logger() -> logging.Logger:
    log = logging.getLogger("natswitch")
    if not log.handlers:
        stream = logging.StreamHandler()
        stream.setFormatter(_JsonFormatter())
        log.addHandler(stream)
        log.propagate = False
    log.setLevel(logging.INFO)
    return log


logger = _build_logger()


_LOG_CONTEXT: dict[str, Any] = {}


def _set_log_context(event: Mapping[str, Any], context: Any) -> None:
    """Set the fields added to every log line of this invocation (no stack id, no URL)."""
    _LOG_CONTEXT.clear()
    _LOG_CONTEXT["request_id"] = str(getattr(context, "aws_request_id", ""))
    if "RequestType" in event:
        _LOG_CONTEXT["cfn_request_id"] = str(event.get("RequestId", ""))
        _LOG_CONTEXT["logical_resource_id"] = str(event.get("LogicalResourceId", ""))


def _log(level: int, message: str, **fields: Any) -> None:
    logger.log(level, message, extra={"fields": {**_LOG_CONTEXT, **fields}})


@dataclass(frozen=True)
class Settings:
    """Configuration read from environment variables."""

    subnet_id: str
    allocation_id: str
    route_table_id: str
    network_stack: str
    app_stack: str
    gateway_name: str
    tags: tuple[tuple[str, str], ...]

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        names = (
            "PUBLIC_SUBNET_ID",
            "EIP_ALLOCATION_ID",
            "PRIVATE_ROUTE_TABLE_ID",
            "NETWORK_STACK_NAME",
            "APP_STACK_NAME",
            "NAT_GATEWAY_NAME",
            "TAG_TEAM_OWNER",
            "TAG_PROJECT_NAME",
            "TAG_APP_NAME",
            "TAG_REPO_NAME",
            "TAG_ENV_TYPE",
        )
        missing = [name for name in names if not env.get(name)]
        if missing:
            raise ConfigurationError(f"missing environment variables: {', '.join(missing)}")
        return cls(
            subnet_id=env["PUBLIC_SUBNET_ID"],
            allocation_id=env["EIP_ALLOCATION_ID"],
            route_table_id=env["PRIVATE_ROUTE_TABLE_ID"],
            network_stack=env["NETWORK_STACK_NAME"],
            app_stack=env["APP_STACK_NAME"],
            gateway_name=env["NAT_GATEWAY_NAME"],
            tags=(
                ("Name", env["NAT_GATEWAY_NAME"]),
                ("team-owner", env["TAG_TEAM_OWNER"]),
                ("project-name", env["TAG_PROJECT_NAME"]),
                ("app-name", env["TAG_APP_NAME"]),
                ("repo-name", env["TAG_REPO_NAME"]),
                ("env-type", env["TAG_ENV_TYPE"]),
            ),
        )


class NatSwitch:
    """Idempotent `on`, `off` and `check` actions over one NAT gateway and one route."""

    def __init__(
        self,
        ec2: Any,
        cloudformation: Any,
        settings: Settings,
        remaining_seconds: Callable[[], float],
        sleep: Callable[[float], None] = time.sleep,
        max_polls: int = MAX_POLLS,
        poll_interval: float = POLL_INTERVAL_SECONDS,
    ) -> None:
        self._ec2 = ec2
        self._cfn = cloudformation
        self._settings = settings
        self._remaining = remaining_seconds
        self._sleep = sleep
        self._max_polls = max_polls
        self._poll_interval = poll_interval

    def run(self, action: str) -> str:
        """Run an action with its stack guards; return a short outcome label."""
        if action == "on":
            return self._guarded_on()
        if action == "off":
            return self._guarded_off()
        if action == "check":
            return self._check()
        raise ValueError(f"unsupported action: {action!r}")

    def on(self, guarded: bool = False) -> str:
        """Ensure the gateway is available and the default route points to it.

        When guarded, the network stack is re-read before every creation so that a run that
        overlaps the stack deletion creates nothing (and removes what it created).
        """
        gateway_id = self._find_gateway_id()
        if gateway_id is None:
            if guarded and self._network_deleting():
                return self._refuse("before creating the gateway")
            gateway_id = self._create_gateway()
        self._wait_available(gateway_id)
        if guarded and self._network_deleting():
            self.off()
            return self._refuse("before creating the route")
        self._ensure_route(gateway_id)
        _log(logging.INFO, "outbound path on", gateway_id=gateway_id)
        return "on"

    def off(self) -> str:
        """Delete the default route and the gateway; succeed when nothing exists."""
        self._delete_route()
        for gateway_id in self._gateway_ids(ACTIVE_STATES):
            self._delete_gateway(gateway_id)
        self._wait_gone()
        _log(logging.INFO, "outbound path off")
        return "off"

    def _network_deleting(self) -> bool:
        return self._stack_status(self._settings.network_stack) == "DELETE_IN_PROGRESS"

    @staticmethod
    def _refuse(when: str) -> str:
        _log(logging.WARNING, f"refused {when}: network stack is being deleted")
        return "refused"

    def _guarded_on(self) -> str:
        if self._network_deleting():
            return self._refuse("at start")
        return self.on(guarded=True)

    def _guarded_off(self) -> str:
        for stack in (self._settings.network_stack, self._settings.app_stack):
            status = self._stack_status(stack)
            if status is not None and status.endswith("_IN_PROGRESS"):
                _log(logging.WARNING, "off skipped: stack operation in progress", stack=stack)
                return "skipped"
        return self.off()

    def _check(self) -> str:
        if self._network_deleting():
            return self._refuse("at start")
        if self._path_is_up():
            _log(logging.INFO, "check passed")
            return "ok"
        _log(logging.ERROR, "check found the outbound path down; running on")
        if self.on(guarded=True) == "refused":
            return "refused"
        raise RecoveredError("outbound path was down at the check and has been restored")

    def _path_is_up(self) -> bool:
        gateway_id = self._find_gateway_id()
        if gateway_id is None or self._gateway_state(gateway_id) != "available":
            return False
        route = self._default_route()
        return (
            route is not None
            and route.get("NatGatewayId") == gateway_id
            and route.get("State") == "active"
        )

    def _stack_status(self, name: str) -> str | None:
        try:
            stacks = self._cfn.describe_stacks(StackName=name)["Stacks"]
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == _STACK_MISSING_CODE:
                return None
            raise
        return str(stacks[0]["StackStatus"]) if stacks else None

    def _gateway_ids(self, states: tuple[str, ...]) -> list[str]:
        response = self._ec2.describe_nat_gateways(
            Filter=[
                {"Name": "tag:Name", "Values": [self._settings.gateway_name]},
                {"Name": "state", "Values": list(states)},
                {"Name": "subnet-id", "Values": [self._settings.subnet_id]},
            ]
        )
        return [str(gateway["NatGatewayId"]) for gateway in response["NatGateways"]]

    def _find_gateway_id(self) -> str | None:
        ids = self._gateway_ids(ACTIVE_STATES)
        return ids[0] if ids else None

    def _gateway_state(self, gateway_id: str) -> str | None:
        response = self._ec2.describe_nat_gateways(NatGatewayIds=[gateway_id])
        gateways = response["NatGateways"]
        return str(gateways[0]["State"]) if gateways else None

    def _create_gateway(self) -> str:
        tags = [{"Key": key, "Value": value} for key, value in self._settings.tags]
        try:
            response = self._ec2.create_nat_gateway(
                SubnetId=self._settings.subnet_id,
                AllocationId=self._settings.allocation_id,
                TagSpecifications=[{"ResourceType": "natgateway", "Tags": tags}],
            )
        except ClientError:
            # A concurrent run may have created it and taken the Elastic IP.
            existing = self._find_gateway_id()
            if existing is None:
                raise
            _log(logging.INFO, "gateway created by a concurrent run", gateway_id=existing)
            return existing
        gateway_id = str(response["NatGateway"]["NatGatewayId"])
        _log(logging.INFO, "gateway created", gateway_id=gateway_id)
        return gateway_id

    def _wait_available(self, gateway_id: str) -> None:
        def check() -> bool:
            state = self._gateway_state(gateway_id)
            if state == "available":
                return True
            if state != "pending":
                raise WaitError(f"gateway {gateway_id} is in state {state}")
            return False

        self._wait(check, f"gateway {gateway_id} to be available")

    def _wait_gone(self) -> None:
        self._wait(lambda: not self._gateway_ids(LIVE_STATES), "gateway to be deleted")

    def _wait(self, done: Callable[[], bool], what: str) -> None:
        for _ in range(self._max_polls):
            if done():
                return
            if self._remaining() - self._poll_interval < WAIT_RESERVE_SECONDS:
                raise WaitError(f"not enough time left to wait for {what}")
            self._sleep(self._poll_interval)
        if done():
            return
        raise WaitError(f"gave up waiting for {what} after {self._max_polls} polls")

    def _default_route(self) -> dict[str, Any] | None:
        response = self._ec2.describe_route_tables(RouteTableIds=[self._settings.route_table_id])
        for table in response["RouteTables"]:
            for route in table.get("Routes", []):
                if route.get("DestinationCidrBlock") == DEFAULT_CIDR:
                    return dict(route)
        return None

    def _ensure_route(self, gateway_id: str) -> None:
        route = self._default_route()
        if route is None:
            try:
                self._ec2.create_route(
                    RouteTableId=self._settings.route_table_id,
                    DestinationCidrBlock=DEFAULT_CIDR,
                    NatGatewayId=gateway_id,
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != _ROUTE_EXISTS_CODE:
                    raise
                self._replace_route(gateway_id)
            return
        if route.get("NatGatewayId") == gateway_id and route.get("State") == "active":
            return
        self._replace_route(gateway_id)

    def _replace_route(self, gateway_id: str) -> None:
        self._ec2.replace_route(
            RouteTableId=self._settings.route_table_id,
            DestinationCidrBlock=DEFAULT_CIDR,
            NatGatewayId=gateway_id,
        )
        _log(logging.INFO, "route replaced", gateway_id=gateway_id)

    def _delete_route(self) -> None:
        if self._default_route() is None:
            return
        try:
            self._ec2.delete_route(
                RouteTableId=self._settings.route_table_id, DestinationCidrBlock=DEFAULT_CIDR
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != _ROUTE_MISSING_CODE:
                raise

    def _delete_gateway(self, gateway_id: str) -> None:
        try:
            self._ec2.delete_nat_gateway(NatGatewayId=gateway_id)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "NatGatewayNotFound":
                raise
        _log(logging.INFO, "gateway deletion requested", gateway_id=gateway_id)


def _settings_from_env() -> Settings:
    return Settings.from_env(os.environ)


def _build_switch(context: Any) -> NatSwitch:
    settings = _settings_from_env()
    return NatSwitch(
        ec2=boto3.client("ec2", config=_BOTO_CONFIG),
        cloudformation=boto3.client("cloudformation", config=_BOTO_CONFIG),
        settings=settings,
        remaining_seconds=lambda: float(context.get_remaining_time_in_millis()) / 1000.0,
        sleep=time.sleep,
    )


def _scrub(text: str, secret: str) -> str:
    return text.replace(secret, "<redacted>") if secret else text


def _validated_response_url(url: object) -> str:
    if not isinstance(url, str):
        raise ResponseDeliveryError("the event has no response URL")
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or parsed.port not in (None, 443)
        or not host.endswith(".amazonaws.com")
    ):
        raise ResponseDeliveryError("the response URL is not an https Amazon Web Services host")
    return url


def _send_response(event: Mapping[str, Any], status: str, reason: str) -> None:
    url = _validated_response_url(event.get("ResponseURL"))
    body = json.dumps(
        {
            "Status": status,
            "Reason": reason,
            "PhysicalResourceId": PHYSICAL_RESOURCE_ID,
            "StackId": event.get("StackId", ""),
            "RequestId": event.get("RequestId", ""),
            "LogicalResourceId": event.get("LogicalResourceId", ""),
            "NoEcho": False,
            "Data": {},
        }
    ).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 - scheme and host validated above
        url, data=body, method="PUT", headers={"Content-Type": "", "Content-Length": str(len(body))}
    )
    try:
        with urllib.request.urlopen(request, timeout=RESPONSE_TIMEOUT_SECONDS):  # noqa: S310
            pass
    except urllib.error.HTTPError as error:
        raise ResponseDeliveryError(f"response rejected with HTTP {error.code}") from None
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise ResponseDeliveryError(f"response not delivered: {type(error).__name__}") from None


def _safe_reason(error: Exception, url: str) -> str:
    """Describe a failure without provider messages (they can carry role or account details)."""
    name = type(error).__name__
    if isinstance(error, ClientError):
        details = error.response.get("Error", {})
        return f"{name}: {details.get('Code', 'Unknown')} ({error.operation_name})"
    if isinstance(error, SwitchError):
        return _scrub(f"{name}: {error}", url)[:MAX_REASON_LENGTH]
    return name


def _handle_custom_resource(event: Mapping[str, Any], context: Any) -> dict[str, Any]:
    url = str(event.get("ResponseURL", ""))
    request_type = event.get("RequestType")
    status = "FAILED"
    reason = "action did not finish"
    try:
        if event.get("ResourceType") != EXPECTED_RESOURCE_TYPE:
            reason = "unexpected resource type"
        elif context.get_remaining_time_in_millis() / 1000.0 < MIN_START_SECONDS:
            reason = "less than 30 seconds of the function timeout remain"
        elif request_type == "Update":
            status, reason = "SUCCESS", "update is a no-op"
        elif request_type in ("Create", "Delete"):
            switch = _build_switch(context)
            outcome = switch.on() if request_type == "Create" else switch.off()
            status, reason = "SUCCESS", f"action finished: {outcome}"
        else:
            reason = "unsupported request type"
    except Exception as error:  # noqa: BLE001 - every failure must reach CloudFormation
        reason = _safe_reason(error, url)
        _log(logging.ERROR, "custom resource action failed", reason=reason)
    finally:
        try:
            _send_response(event, status, reason)
        except ResponseDeliveryError as error:
            _log(logging.ERROR, "response not delivered", reason=_scrub(str(error), url))
            raise
    _log(logging.INFO, "custom resource finished", request_type=request_type, status=status)
    return {"status": status}


def handler(event: Mapping[str, Any], context: Any) -> dict[str, Any]:
    """Lambda entry point for scheduled actions and CloudFormation custom resource events."""
    _set_log_context(event, context)
    if "RequestType" in event:
        return _handle_custom_resource(event, context)
    action = event.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        _log(logging.ERROR, "unsupported action received")
        raise ValueError("unsupported action")
    outcome = _build_switch(context).run(action)
    return {"action": action, "outcome": outcome}
