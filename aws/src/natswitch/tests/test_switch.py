"""Switch actions on, off and check (task 8.1) against a moto EC2 network."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

import pytest
from botocore.exceptions import ClientError
from conftest import (
    APP_STACK,
    GATEWAY_NAME,
    NETWORK_STACK,
    TAG_VALUES,
    FakeClock,
    FakeCloudFormation,
    Network,
    default_route,
    env_for,
    live_gateways,
)

import handler

MakeSwitch = Callable[..., handler.NatSwitch]


class Ec2Proxy:
    """Delegates to the real client; selected calls can be replaced and every call is recorded."""

    def __init__(self, real: Any, **overrides: Callable[..., Any]) -> None:
        self._real = real
        self._overrides = overrides
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Callable[..., Any]:
        def call(**kwargs: Any) -> Any:
            self.calls.append(name)
            if name in self._overrides:
                return self._overrides[name](**kwargs)
            return getattr(self._real, name)(**kwargs)

        return call


def client_error(code: str, operation: str = "Op") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


def tags_of(gateway: dict[str, Any]) -> dict[str, str]:
    return {tag["Key"]: tag["Value"] for tag in gateway["Tags"]}


# --- on ---------------------------------------------------------------------------------------


def test_on_creates_tagged_gateway_waits_and_creates_route(
    network: Network, make_switch: MakeSwitch
) -> None:
    assert make_switch().run("on") == "on"

    (gateway,) = live_gateways(network.ec2)
    assert gateway["SubnetId"] == network.subnet_id
    assert gateway["NatGatewayAddresses"][0]["AllocationId"] == network.allocation_id
    assert tags_of(gateway) == {"Name": GATEWAY_NAME, **TAG_VALUES}
    route = default_route(network.ec2, network.route_table_id)
    assert route is not None
    assert route["NatGatewayId"] == gateway["NatGatewayId"]


def test_on_twice_converges_on_one_gateway(network: Network, make_switch: MakeSwitch) -> None:
    switch = make_switch()
    switch.run("on")
    switch.run("on")

    assert len(live_gateways(network.ec2)) == 1


def test_on_ignores_deleted_gateway_with_same_name(
    network: Network, make_switch: MakeSwitch
) -> None:
    switch = make_switch()
    switch.on()
    (old,) = live_gateways(network.ec2)
    network.ec2.delete_nat_gateway(NatGatewayId=old["NatGatewayId"])
    # Moto keeps the address associated after deletion; a fresh one stands in for the release.
    fresh = network.ec2.allocate_address(Domain="vpc")["AllocationId"]
    switch = make_switch(settings=dataclasses.replace(network.settings, allocation_id=fresh))

    switch.on()

    (new,) = live_gateways(network.ec2)
    assert new["NatGatewayId"] != old["NatGatewayId"]
    route = default_route(network.ec2, network.route_table_id)
    assert route is not None
    assert route["NatGatewayId"] == new["NatGatewayId"]


def test_on_replaces_blackhole_route(network: Network, make_switch: MakeSwitch) -> None:
    make_switch().on()
    (gateway,) = live_gateways(network.ec2)
    real_describe = network.ec2.describe_route_tables

    def blackhole(**kwargs: Any) -> Any:
        response = real_describe(**kwargs)
        for route in response["RouteTables"][0]["Routes"]:
            if route.get("DestinationCidrBlock") == "0.0.0.0/0":
                route["State"] = "blackhole"
        return response

    proxy = Ec2Proxy(network.ec2, describe_route_tables=blackhole)
    make_switch(ec2=proxy).on()

    assert "replace_route" in proxy.calls
    assert "create_route" not in proxy.calls


def test_on_replaces_route_that_points_to_another_gateway(
    network: Network, make_switch: MakeSwitch
) -> None:
    make_switch().on()
    (gateway,) = live_gateways(network.ec2)
    other = network.ec2.create_nat_gateway(
        SubnetId=network.subnet_id,
        AllocationId=network.ec2.allocate_address(Domain="vpc")["AllocationId"],
    )["NatGateway"]["NatGatewayId"]
    network.ec2.replace_route(
        RouteTableId=network.route_table_id, DestinationCidrBlock="0.0.0.0/0", NatGatewayId=other
    )

    make_switch().on()

    route = default_route(network.ec2, network.route_table_id)
    assert route is not None
    assert route["NatGatewayId"] == gateway["NatGatewayId"]


def test_on_without_change_makes_no_write_call(network: Network, make_switch: MakeSwitch) -> None:
    make_switch().on()
    proxy = Ec2Proxy(network.ec2)

    make_switch(ec2=proxy).on()

    writes = {"create_nat_gateway", "create_route", "replace_route", "delete_route"}
    assert not writes & set(proxy.calls)


def test_concurrent_on_converges_when_create_loses_the_race(
    network: Network, make_switch: MakeSwitch
) -> None:
    def lose_race(**kwargs: Any) -> Any:
        network.ec2.create_nat_gateway(**kwargs)
        raise client_error("Resource.AlreadyAssociated", "CreateNatGateway")

    proxy = Ec2Proxy(network.ec2, create_nat_gateway=lose_race)
    make_switch(ec2=proxy).on()

    assert len(live_gateways(network.ec2)) == 1
    assert default_route(network.ec2, network.route_table_id) is not None


def test_create_failure_without_a_gateway_is_raised(
    network: Network, make_switch: MakeSwitch
) -> None:
    def refuse(**_: Any) -> Any:
        raise client_error("UnauthorizedOperation", "CreateNatGateway")

    with pytest.raises(ClientError):
        make_switch(ec2=Ec2Proxy(network.ec2, create_nat_gateway=refuse)).on()


def test_concurrent_on_converges_when_route_appears_between_read_and_create(
    network: Network, make_switch: MakeSwitch
) -> None:
    def lose_race(**kwargs: Any) -> Any:
        network.ec2.create_route(**kwargs)
        raise client_error("RouteAlreadyExists", "CreateRoute")

    proxy = Ec2Proxy(network.ec2, create_route=lose_race)
    make_switch(ec2=proxy).on()

    assert "replace_route" in proxy.calls


def test_route_creation_error_other_than_exists_is_raised(
    network: Network, make_switch: MakeSwitch
) -> None:
    def refuse(**_: Any) -> Any:
        raise client_error("UnauthorizedOperation", "CreateRoute")

    with pytest.raises(ClientError):
        make_switch(ec2=Ec2Proxy(network.ec2, create_route=refuse)).on()


# --- waits ------------------------------------------------------------------------------------


def pending_then_available(network: Network, pending_polls: int) -> Ec2Proxy:
    real = network.ec2.describe_nat_gateways
    remaining = {"pending": pending_polls}

    def describe(**kwargs: Any) -> Any:
        response = real(**kwargs)
        if "NatGatewayIds" in kwargs and remaining["pending"] > 0:
            remaining["pending"] -= 1
            response["NatGateways"][0]["State"] = "pending"
        return response

    return Ec2Proxy(network.ec2, describe_nat_gateways=describe)


def test_on_waits_while_pending(
    network: Network, make_switch: MakeSwitch, clock: FakeClock
) -> None:
    make_switch(ec2=pending_then_available(network, 3)).on()

    assert clock.sleeps == [10.0, 10.0, 10.0]
    assert default_route(network.ec2, network.route_table_id) is not None


def test_wait_stops_after_the_maximum_number_of_polls(
    network: Network, make_switch: MakeSwitch, clock: FakeClock
) -> None:
    proxy = pending_then_available(network, 10_000)

    with pytest.raises(handler.WaitError, match="gave up"):
        make_switch(ec2=proxy, max_polls=5).on()

    assert len(clock.sleeps) == 5
    assert default_route(network.ec2, network.route_table_id) is None


def test_default_poll_budget_fits_the_function_timeout() -> None:
    assert handler.MAX_POLLS * handler.POLL_INTERVAL_SECONDS < 840 - handler.WAIT_RESERVE_SECONDS


def test_wait_stops_when_less_than_the_reserve_remains(
    network: Network, make_switch: MakeSwitch, clock: FakeClock
) -> None:
    clock.remaining = handler.WAIT_RESERVE_SECONDS + 25.0

    with pytest.raises(handler.WaitError, match="not enough time"):
        make_switch(ec2=pending_then_available(network, 10_000)).on()

    assert clock.sleeps == [10.0, 10.0]
    assert clock.remaining >= handler.WAIT_RESERVE_SECONDS


def test_wait_fails_when_the_gateway_enters_a_failed_state(
    network: Network, make_switch: MakeSwitch
) -> None:
    real = network.ec2.describe_nat_gateways

    def failed(**kwargs: Any) -> Any:
        response = real(**kwargs)
        if "NatGatewayIds" in kwargs:
            response["NatGateways"][0]["State"] = "failed"
        return response

    with pytest.raises(handler.WaitError, match="failed"):
        make_switch(ec2=Ec2Proxy(network.ec2, describe_nat_gateways=failed)).on()


# --- off --------------------------------------------------------------------------------------


def test_off_deletes_route_and_gateway(network: Network, make_switch: MakeSwitch) -> None:
    switch = make_switch()
    switch.on()

    assert switch.run("off") == "off"

    assert live_gateways(network.ec2) == []
    assert default_route(network.ec2, network.route_table_id) is None


def test_off_with_nothing_to_delete_succeeds(network: Network, make_switch: MakeSwitch) -> None:
    proxy = Ec2Proxy(network.ec2)

    assert make_switch(ec2=proxy).run("off") == "off"

    assert "delete_route" not in proxy.calls
    assert "delete_nat_gateway" not in proxy.calls


def test_off_tolerates_resources_removed_by_a_concurrent_run(
    network: Network, make_switch: MakeSwitch
) -> None:
    make_switch().on()

    def gone_route(**_: Any) -> Any:
        raise client_error("InvalidRoute.NotFound", "DeleteRoute")

    def gone_gateway(**kwargs: Any) -> Any:
        network.ec2.delete_nat_gateway(**kwargs)
        raise client_error("NatGatewayNotFound", "DeleteNatGateway")

    proxy = Ec2Proxy(network.ec2, delete_route=gone_route, delete_nat_gateway=gone_gateway)
    make_switch(ec2=proxy).off()


def test_off_raises_unexpected_delete_errors(network: Network, make_switch: MakeSwitch) -> None:
    make_switch().on()

    def refuse(**_: Any) -> Any:
        raise client_error("UnauthorizedOperation")

    with pytest.raises(ClientError):
        make_switch(ec2=Ec2Proxy(network.ec2, delete_route=refuse)).off()
    with pytest.raises(ClientError):
        make_switch(ec2=Ec2Proxy(network.ec2, delete_nat_gateway=refuse)).off()


def test_off_waits_until_the_gateway_is_gone(
    network: Network, make_switch: MakeSwitch, clock: FakeClock
) -> None:
    make_switch().on()
    real = network.ec2.describe_nat_gateways
    deleting = {"polls": 2}

    def describe(**kwargs: Any) -> Any:
        response = real(**kwargs)
        listing = "Filter" in kwargs and "deleting" in kwargs["Filter"][1]["Values"]
        if listing and deleting["polls"] > 0:
            deleting["polls"] -= 1
            return {"NatGateways": [{"NatGatewayId": "nat-1", "State": "deleting"}]}
        return response

    make_switch(ec2=Ec2Proxy(network.ec2, describe_nat_gateways=describe)).off()

    assert clock.sleeps == [10.0, 10.0]


def test_off_stops_waiting_after_the_maximum_number_of_polls(
    network: Network, make_switch: MakeSwitch, clock: FakeClock
) -> None:
    def stuck(**kwargs: Any) -> Any:
        if "Filter" in kwargs and "deleting" in kwargs["Filter"][1]["Values"]:
            return {"NatGateways": [{"NatGatewayId": "nat-1", "State": "deleting"}]}
        return {"NatGateways": []}

    with pytest.raises(handler.WaitError, match="gave up"):
        make_switch(ec2=Ec2Proxy(network.ec2, describe_nat_gateways=stuck), max_polls=4).off()

    assert len(clock.sleeps) == 4


# --- stack guards -----------------------------------------------------------------------------


@pytest.mark.parametrize("stack", [NETWORK_STACK, APP_STACK])
@pytest.mark.parametrize(
    "status", ["UPDATE_IN_PROGRESS", "CREATE_IN_PROGRESS", "DELETE_IN_PROGRESS"]
)
def test_off_skips_while_a_stack_operation_is_in_progress(
    network: Network, make_switch: MakeSwitch, cfn: FakeCloudFormation, stack: str, status: str
) -> None:
    make_switch().on()
    cfn.statuses[stack] = status
    proxy = Ec2Proxy(network.ec2)

    assert make_switch(ec2=proxy).run("off") == "skipped"

    assert "delete_nat_gateway" not in proxy.calls
    assert len(live_gateways(network.ec2)) == 1


def test_off_runs_when_stacks_are_settled_or_absent(
    network: Network, make_switch: MakeSwitch, cfn: FakeCloudFormation
) -> None:
    make_switch().on()
    cfn.statuses[NETWORK_STACK] = "UPDATE_COMPLETE"

    assert make_switch().run("off") == "off"


@pytest.mark.parametrize("action", ["on", "check"])
def test_on_and_check_refuse_while_the_network_stack_is_deleting(
    network: Network, make_switch: MakeSwitch, cfn: FakeCloudFormation, action: str
) -> None:
    cfn.statuses[NETWORK_STACK] = "DELETE_IN_PROGRESS"
    proxy = Ec2Proxy(network.ec2)

    assert make_switch(ec2=proxy).run(action) == "refused"

    assert live_gateways(network.ec2) == []
    assert "create_nat_gateway" not in proxy.calls


def test_on_proceeds_while_the_network_stack_is_updating(
    network: Network, make_switch: MakeSwitch, cfn: FakeCloudFormation
) -> None:
    cfn.statuses[NETWORK_STACK] = "UPDATE_IN_PROGRESS"
    cfn.statuses[APP_STACK] = "UPDATE_IN_PROGRESS"

    assert make_switch().run("on") == "on"


def test_unexpected_stack_error_is_raised(network: Network, make_switch: MakeSwitch) -> None:
    class Denied(FakeCloudFormation):
        def describe_stacks(self, StackName: str) -> dict[str, Any]:  # noqa: N803
            raise client_error("AccessDenied", "DescribeStacks")

    switch = handler.NatSwitch(
        network.ec2, Denied(), network.settings, lambda: 840.0, lambda _: None
    )
    with pytest.raises(ClientError):
        switch.run("on")


# --- check ------------------------------------------------------------------------------------


def test_check_passes_when_the_path_is_up(network: Network, make_switch: MakeSwitch) -> None:
    make_switch().on()
    proxy = Ec2Proxy(network.ec2)

    assert make_switch(ec2=proxy).run("check") == "ok"

    assert "create_nat_gateway" not in proxy.calls


def test_check_recovers_a_missing_gateway_then_raises(
    network: Network, make_switch: MakeSwitch
) -> None:
    with pytest.raises(handler.RecoveredError):
        make_switch().run("check")

    assert len(live_gateways(network.ec2)) == 1
    assert default_route(network.ec2, network.route_table_id) is not None


def test_check_recovers_a_missing_route_then_raises(
    network: Network, make_switch: MakeSwitch
) -> None:
    make_switch().on()
    network.ec2.delete_route(RouteTableId=network.route_table_id, DestinationCidrBlock="0.0.0.0/0")

    with pytest.raises(handler.RecoveredError):
        make_switch().run("check")

    assert default_route(network.ec2, network.route_table_id) is not None


def test_check_recovers_a_pending_gateway(network: Network, make_switch: MakeSwitch) -> None:
    make_switch().on()

    with pytest.raises(handler.RecoveredError):
        make_switch(ec2=pending_then_available(network, 1)).run("check")


# --- configuration and input ------------------------------------------------------------------


def test_unknown_action_is_rejected(make_switch: MakeSwitch) -> None:
    with pytest.raises(ValueError, match="unsupported action"):
        make_switch().run("restart")


def test_settings_report_every_missing_variable() -> None:
    env = env_for("subnet-1", "eipalloc-1", "rtb-1")
    del env["NAT_GATEWAY_NAME"]
    del env["TAG_ENV_TYPE"]

    with pytest.raises(handler.ConfigurationError) as error:
        handler.Settings.from_env(env)

    assert "NAT_GATEWAY_NAME" in str(error.value)
    assert "TAG_ENV_TYPE" in str(error.value)


# --- time bound, guarded creation, subnet filter ----------------------------------------------


def test_wait_reserve_covers_the_worst_case_after_the_last_wait_check() -> None:
    config = handler._BOTO_CONFIG
    attempts = config.retries["total_max_attempts"]
    worst_call = attempts * (config.connect_timeout + config.read_timeout) + (
        handler.BACKOFF_ALLOWANCE_SECONDS
    )
    # One poll call, describe + create + replace of the route, then the response PUT.
    worst_tail = 4 * worst_call + handler.RESPONSE_TIMEOUT_SECONDS

    assert worst_call == handler.WORST_CALL_SECONDS
    assert worst_tail <= handler.WAIT_RESERVE_SECONDS
    assert handler.WAIT_RESERVE_SECONDS < 840 - handler.MAX_POLLS * handler.POLL_INTERVAL_SECONDS


class FlippingCloudFormation(FakeCloudFormation):
    """Reports DELETE_IN_PROGRESS for the network stack from the given call on."""

    def __init__(self, flip_at_call: int) -> None:
        super().__init__()
        self._flip_at = flip_at_call
        self._network_calls = 0

    def describe_stacks(self, StackName: str) -> dict[str, Any]:  # noqa: N803
        self.statuses[StackName] = "UPDATE_COMPLETE"
        if StackName == NETWORK_STACK:
            self._network_calls += 1
            if self._network_calls >= self._flip_at:
                self.statuses[StackName] = "DELETE_IN_PROGRESS"
        return super().describe_stacks(StackName)


def switch_with(network: Network, cfn: FakeCloudFormation, clock: FakeClock) -> handler.NatSwitch:
    return handler.NatSwitch(
        network.ec2, cfn, network.settings, clock.remaining_seconds, clock.sleep
    )


def test_scheduled_on_creates_nothing_when_deletion_starts_before_the_gateway(
    network: Network, clock: FakeClock
) -> None:
    cfn = FlippingCloudFormation(flip_at_call=2)

    assert switch_with(network, cfn, clock).run("on") == "refused"

    assert live_gateways(network.ec2) == []
    assert default_route(network.ec2, network.route_table_id) is None


def test_scheduled_on_removes_what_it_created_when_deletion_starts_before_the_route(
    network: Network, clock: FakeClock
) -> None:
    cfn = FlippingCloudFormation(flip_at_call=3)

    assert switch_with(network, cfn, clock).run("on") == "refused"

    assert live_gateways(network.ec2) == []
    assert default_route(network.ec2, network.route_table_id) is None


def test_check_recovery_is_also_refused_when_deletion_starts(
    network: Network, clock: FakeClock
) -> None:
    cfn = FlippingCloudFormation(flip_at_call=2)

    assert switch_with(network, cfn, clock).run("check") == "refused"

    assert live_gateways(network.ec2) == []


def test_gateway_lookup_ignores_a_same_named_gateway_in_another_subnet(
    network: Network, make_switch: MakeSwitch
) -> None:
    vpc = network.ec2.describe_subnets(SubnetIds=[network.subnet_id])["Subnets"][0]["VpcId"]
    other_subnet = network.ec2.create_subnet(VpcId=vpc, CidrBlock="10.51.1.0/24")["Subnet"][
        "SubnetId"
    ]
    other = network.ec2.create_nat_gateway(
        SubnetId=other_subnet,
        AllocationId=network.ec2.allocate_address(Domain="vpc")["AllocationId"],
        TagSpecifications=[
            {"ResourceType": "natgateway", "Tags": [{"Key": "Name", "Value": GATEWAY_NAME}]}
        ],
    )["NatGateway"]["NatGatewayId"]

    make_switch().on()

    mine = [g for g in live_gateways(network.ec2) if g["SubnetId"] == network.subnet_id]
    assert len(mine) == 1
    assert mine[0]["NatGatewayId"] != other
