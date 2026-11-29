"""CloudFormation custom resource contract and entry point (task 8.2)."""

from __future__ import annotations

import io
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from conftest import NETWORK_STACK, FakeCloudFormation, Network, env_for, live_gateways

import handler

SIGNED_URL = "https://cloudformation-custom-resource-response-useast2.s3.us-east-2.amazonaws.com/x?X-Amz-Signature=sekret"


class Context:
    def __init__(self, remaining_ms: int = 840_000) -> None:
        self.remaining_ms = remaining_ms
        self.aws_request_id = "lambda-request-1"

    def get_remaining_time_in_millis(self) -> int:
        return self.remaining_ms


class Sent:
    """Captures the PUT requests that would reach CloudFormation."""

    def __init__(self) -> None:
        self.requests: list[urllib.request.Request] = []
        self.failure: Exception | None = None

    def urlopen(self, request: urllib.request.Request, timeout: float) -> Any:
        assert timeout > 0
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        return io.BytesIO(b"")

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.data) for r in self.requests]  # type: ignore[arg-type]


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    capture = Sent()
    monkeypatch.setattr(urllib.request, "urlopen", capture.urlopen)
    return capture


@pytest.fixture
def wired(network: Network, cfn: FakeCloudFormation, monkeypatch: pytest.MonkeyPatch) -> Network:
    for key, value in env_for(
        network.subnet_id, network.allocation_id, network.route_table_id
    ).items():
        monkeypatch.setenv(key, value)
    real_client = boto3.client

    def client(service: str, **kwargs: Any) -> Any:
        return cfn if service == "cloudformation" else real_client(service, **kwargs)

    monkeypatch.setattr(boto3, "client", client)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    return network


def custom_event(request_type: str, url: str = SIGNED_URL) -> dict[str, Any]:
    return {
        "RequestType": request_type,
        "ResourceType": "Custom::NatSwitch",
        "ResponseURL": url,
        "StackId": "stack-id",
        "RequestId": "request-id",
        "LogicalResourceId": "NatSwitchResource",
    }


@pytest.mark.parametrize("request_type", ["Create", "Update", "Delete"])
def test_one_success_response_per_event_with_the_constant_physical_id(
    wired: Network, sent: Sent, request_type: str
) -> None:
    result = handler.handler(custom_event(request_type), Context())

    assert result == {"status": "SUCCESS"}
    (body,) = sent.bodies()
    assert body["Status"] == "SUCCESS"
    assert body["PhysicalResourceId"] == handler.PHYSICAL_RESOURCE_ID
    assert body["StackId"] == "stack-id"
    assert body["RequestId"] == "request-id"
    assert body["LogicalResourceId"] == "NatSwitchResource"
    request = sent.requests[0]
    assert request.get_method() == "PUT"
    assert request.get_header("Content-type") == ""


def test_create_turns_the_path_on_and_delete_turns_it_off(wired: Network, sent: Sent) -> None:
    handler.handler(custom_event("Create"), Context())
    assert len(live_gateways(wired.ec2)) == 1

    handler.handler(custom_event("Delete"), Context())
    assert live_gateways(wired.ec2) == []


def test_delete_runs_off_even_while_the_network_stack_is_deleting(
    wired: Network, sent: Sent, cfn: FakeCloudFormation
) -> None:
    handler.handler(custom_event("Create"), Context())
    cfn.statuses[NETWORK_STACK] = "DELETE_IN_PROGRESS"

    handler.handler(custom_event("Delete"), Context())

    assert live_gateways(wired.ec2) == []


def test_update_makes_no_ec2_or_stack_call(
    wired: Network, sent: Sent, cfn: FakeCloudFormation, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*_: Any, **__: Any) -> Any:
        raise AssertionError("update must not build a client")

    monkeypatch.setattr(boto3, "client", forbidden)

    handler.handler(custom_event("Update"), Context())

    assert cfn.calls == []
    assert sent.bodies()[0]["Status"] == "SUCCESS"


def test_failed_action_sends_failed_with_a_reason(
    wired: Network, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken(FakeCloudFormation):
        def describe_stacks(self, StackName: str) -> dict[str, Any]:  # noqa: N803
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "Op")

    monkeypatch.setattr(handler, "_build_switch", lambda _: _raise(RuntimeError("boom")))

    result = handler.handler(custom_event("Create"), Context())

    assert result == {"status": "FAILED"}
    (body,) = sent.bodies()
    assert body["Status"] == "FAILED"
    assert body["Reason"] == "RuntimeError"
    assert body["PhysicalResourceId"] == handler.PHYSICAL_RESOURCE_ID


def _raise(error: BaseException) -> Any:
    raise error


def test_missing_configuration_sends_failed(
    wired: Network, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NAT_GATEWAY_NAME")

    handler.handler(custom_event("Create"), Context())

    (body,) = sent.bodies()
    assert body["Status"] == "FAILED"
    assert "NAT_GATEWAY_NAME" in body["Reason"]


def test_low_remaining_time_sends_failed_without_any_ec2_call(
    wired: Network, sent: Sent, cfn: FakeCloudFormation
) -> None:
    handler.handler(custom_event("Create"), Context(remaining_ms=29_000))

    (body,) = sent.bodies()
    assert body["Status"] == "FAILED"
    assert "30 seconds" in body["Reason"]
    assert cfn.calls == []
    assert live_gateways(wired.ec2) == []


def test_unsupported_request_type_sends_failed(wired: Network, sent: Sent) -> None:
    handler.handler(custom_event("Purge"), Context())

    assert sent.bodies()[0]["Status"] == "FAILED"


def test_a_base_exception_still_sends_the_response(
    wired: Network, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handler, "_build_switch", lambda _: _raise(KeyboardInterrupt()))

    with pytest.raises(KeyboardInterrupt):
        handler.handler(custom_event("Create"), Context())

    assert sent.bodies()[0]["Status"] == "FAILED"


# --- response URL handling --------------------------------------------------------------------


def test_response_url_is_absent_from_logs_and_response_body(
    wired: Network, sent: Sent, monkeypatch: pytest.MonkeyPatch, log_lines: Callable[[], list[str]]
) -> None:
    monkeypatch.setattr(
        handler,
        "_build_switch",
        lambda _: _raise(handler.WaitError(f"failed calling {SIGNED_URL}")),
    )

    handler.handler(custom_event("Create"), Context())
    handler.handler(custom_event("Update"), Context())

    logged = "\n".join(log_lines())
    assert logged
    assert "sekret" not in logged
    assert "sekret" not in json.dumps(sent.bodies())
    assert "<redacted>" in sent.bodies()[0]["Reason"]


@pytest.mark.parametrize(
    "url",
    [
        "http://bucket.s3.amazonaws.com/x",
        "file:///etc/passwd",
        "https://evil.example.com/x",
        "https://amazonaws.com.evil.example/x",
        "https://bucket.s3.amazonaws.com:8443/x",
        "",
    ],
)
def test_untrusted_response_urls_are_not_called(
    wired: Network, sent: Sent, url: str, log_lines: Callable[[], list[str]]
) -> None:
    with pytest.raises(handler.ResponseDeliveryError):
        handler.handler(custom_event("Update", url=url), Context())

    assert sent.requests == []
    assert url == "" or url not in "\n".join(log_lines())


def test_missing_response_url_is_an_error(wired: Network, sent: Sent) -> None:
    event = custom_event("Update")
    del event["ResponseURL"]

    with pytest.raises(handler.ResponseDeliveryError):
        handler.handler(event, Context())


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.HTTPError(SIGNED_URL, 403, "Forbidden", None, None),  # type: ignore[arg-type]
        urllib.error.URLError(f"unreachable {SIGNED_URL}"),
        TimeoutError(SIGNED_URL),
    ],
)
def test_delivery_failure_is_raised_without_the_url(
    wired: Network, sent: Sent, failure: Exception, log_lines: Callable[[], list[str]]
) -> None:
    sent.failure = failure

    with pytest.raises(handler.ResponseDeliveryError) as error:
        handler.handler(custom_event("Update"), Context())

    assert "sekret" not in str(error.value)
    assert "sekret" not in "\n".join(log_lines())


# --- direct invocation entry point ------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "gateways"),
    [("on", 1), ("check", 1), ("off", 0)],
)
def test_scheduled_actions_return_an_outcome(wired: Network, action: str, gateways: int) -> None:
    if action == "check":
        handler.handler({"action": "on"}, Context())
    result = handler.handler({"action": action}, Context())

    assert result["action"] == action
    assert len(live_gateways(wired.ec2)) == gateways


def test_scheduled_check_fails_the_invocation_after_recovery(wired: Network) -> None:
    with pytest.raises(handler.RecoveredError):
        handler.handler({"action": "check"}, Context())

    assert len(live_gateways(wired.ec2)) == 1


@pytest.mark.parametrize("event", [{}, {"action": "restart"}, {"action": 7}, {"action": None}])
def test_unknown_or_malformed_actions_are_rejected(wired: Network, event: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="unsupported action"):
        handler.handler(event, Context())


def test_logs_are_json_lines(wired: Network, log_lines: Callable[[], list[str]]) -> None:
    handler.handler({"action": "on"}, Context())

    entries = [json.loads(line) for line in log_lines()]
    assert entries
    assert {"level", "message"} <= set(entries[0])


# --- resource type, provider messages, correlation fields -------------------------------------


@pytest.mark.parametrize("resource_type", ["Custom::Other", None])
def test_unexpected_resource_type_is_answered_failed_without_any_action(
    wired: Network, sent: Sent, cfn: FakeCloudFormation, resource_type: str | None
) -> None:
    event = custom_event("Create")
    if resource_type is None:
        del event["ResourceType"]
    else:
        event["ResourceType"] = resource_type

    handler.handler(event, Context())

    (body,) = sent.bodies()
    assert body["Status"] == "FAILED"
    assert "resource type" in body["Reason"]
    assert cfn.calls == []


def test_provider_message_is_not_copied_to_reason_or_logs(
    wired: Network,
    sent: Sent,
    monkeypatch: pytest.MonkeyPatch,
    log_lines: Callable[[], list[str]],
) -> None:
    detail = "User: arn:aws:sts::123456789012:assumed-role/r/s is not authorized"
    error = ClientError(
        {"Error": {"Code": "UnauthorizedOperation", "Message": detail}}, "CreateNatGateway"
    )
    monkeypatch.setattr(handler, "_build_switch", lambda _: _raise(error))

    handler.handler(custom_event("Create"), Context())

    (body,) = sent.bodies()
    assert body["Reason"] == "ClientError: UnauthorizedOperation (CreateNatGateway)"
    assert "123456789012" not in json.dumps(body) + "\n".join(log_lines())


def test_every_log_line_carries_the_request_id_and_custom_resource_ids(
    wired: Network, sent: Sent, log_lines: Callable[[], list[str]]
) -> None:
    handler.handler(custom_event("Create"), Context())

    entries = [json.loads(line) for line in log_lines()]
    assert entries
    for entry in entries:
        assert entry["request_id"] == "lambda-request-1"
        assert entry["cfn_request_id"] == "request-id"
        assert entry["logical_resource_id"] == "NatSwitchResource"
        assert "stack-id" not in json.dumps(entry)


def test_scheduled_log_lines_carry_only_the_request_id(
    wired: Network, log_lines: Callable[[], list[str]]
) -> None:
    handler.handler({"action": "off"}, Context())

    entries = [json.loads(line) for line in log_lines()]
    assert entries
    assert all(e["request_id"] == "lambda-request-1" and "cfn_request_id" not in e for e in entries)
