"""Front checks: each pass and each fail against small fakes; no value reaches a message."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

import front_checks
from fakes import FakeFactory, FakeSsm, Output, client_error
from iac_common import ScriptError
from mask import Masker
from support import FAKE_ACCOUNT

REGION = "us-east-2"
BOUNDARY = "iamp-useast2-baseline-boundary-org"
CERT_ARN = f"arn:aws:acm:{REGION}:{FAKE_ACCOUNT}:certificate/fake-certificate-id"
BUCKET = "fake-artifacts-bucket-0001"
POOL = "us-east-2_FakePool1"
CLIENT = "fakeclientid0123456789abcd"
ROLE = f"arn:aws:iam::{FAKE_ACCOUNT}:role/fake-deploy-role"
ORIGIN = "https://web.example.test"
HOST = "api.example.test"
FOUNDATION = "stk-useast2-oecalc-instance-foundation-dev"
APP = "stk-useast2-oecalc-instance-app-dev"
ALIAS = "alias/kms-useast2-oecalc-instance-dev"
DNS_PARAMETER = "/oecalc/dev/api-backends/instance/dns-name"
ZONE_PARAMETER = "/oecalc/dev/api-backends/instance/hosted-zone-id"
NOON = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)  # 12:00 in America/Panama
NIGHT = datetime(2026, 12, 15, 3, 0, tzinfo=UTC)  # 22:00 in America/Panama

ENVIRON = {
    "AWS_ACCOUNT_ID": FAKE_ACCOUNT,
    "ROLE_ARN": ROLE,
    "COGNITO_USER_POOL_ID": POOL,
    "COGNITO_APP_CLIENT_ID": CLIENT,
    "ALLOWED_ORIGIN": ORIGIN,
    "API_HOST_NAME": HOST,
}


class Sts:
    def __init__(self, account: str = FAKE_ACCOUNT, error: str | None = None) -> None:
        self.account = account
        self.error = error

    def get_caller_identity(self) -> dict[str, str]:
        if self.error:
            raise client_error(self.error, operation="GetCallerIdentity")
        return {"Account": self.account}


class Iam:
    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.arns: list[str] = []

    def get_policy(self, **kwargs: Any) -> dict[str, Any]:
        self.arns.append(kwargs["PolicyArn"])
        if self.error:
            raise client_error(self.error, operation="GetPolicy")
        return {"Policy": {}}


class Acm:
    def __init__(self, status: str = "ISSUED", error: str | None = None) -> None:
        self.status = status
        self.error = error

    def describe_certificate(self, **kwargs: Any) -> dict[str, Any]:
        if self.error:
            raise client_error(self.error, f"arn {FAKE_ACCOUNT}", "DescribeCertificate")
        return {"Certificate": {"Status": self.status}}


class Stacks:
    """describe_stacks over a set of existing stack names."""

    def __init__(self, existing: set[str] | None = None, error: str | None = None) -> None:
        self.existing = existing or set()
        self.error = error

    def describe_stacks(self, **kwargs: Any) -> dict[str, Any]:
        if self.error:
            raise client_error(self.error, operation="DescribeStacks")
        name = kwargs["StackName"]
        if name not in self.existing:
            raise client_error("ValidationError", f"Stack with id {name} does not exist", "DescribeStacks")
        return {"Stacks": [{"StackName": name}]}


class Kms:
    def __init__(self, aliases: list[str] | None = None, per_page: int = 100) -> None:
        self.aliases = aliases or []
        self.per_page = per_page

    def list_aliases(self, **kwargs: Any) -> dict[str, Any]:
        start = int(kwargs.get("Marker", 0))
        chunk = self.aliases[start : start + self.per_page]
        end = start + self.per_page
        page: dict[str, Any] = {"Aliases": [{"AliasName": a} for a in chunk], "Truncated": end < len(self.aliases)}
        if page["Truncated"]:
            page["NextMarker"] = str(end)
        return page


class S3:
    def __init__(self, head_error: str | None = None, location: str | None = REGION, location_error: bool = False):
        self.head_error = head_error
        self.location = location
        self.location_error = location_error
        self.head_calls: list[dict[str, Any]] = []

    def head_bucket(self, **kwargs: Any) -> dict[str, Any]:
        self.head_calls.append(kwargs)
        if self.head_error:
            raise client_error(self.head_error, operation="HeadBucket")
        return {}

    def get_bucket_location(self, **kwargs: Any) -> dict[str, Any]:
        if self.location_error:
            raise client_error("AccessDenied", operation="GetBucketLocation")
        return {"LocationConstraint": self.location}


class Ssm(FakeSsm):
    """FakeSsm with the default parameters of the checks."""

    def __init__(self, values: dict[str, str] | None = None):
        defaults = {
            "/oecalc/dev/api-certificate-arn": CERT_ARN,
            "/oecalc/prod/api-certificate-arn": CERT_ARN,
            "/addons/org/sam-artifacts/bucket-name": BUCKET,
            "/addons/org/elb-logs/bucket-name": "fake-elb-logs-bucket-0001",
        }
        super().__init__({**defaults, **(values or {})})


def world(**overrides: Any) -> FakeFactory:
    clients: dict[str, Any] = {
        "sts": Sts(),
        "iam": Iam(),
        "acm": Acm(),
        "cloudformation": Stacks(),
        "kms": Kms(),
        "s3": S3(),
        "ssm": Ssm(),
    }
    return FakeFactory(**{**clients, **overrides})


def run(
    factory: FakeFactory,
    env: str = "dev",
    aws_root: Path | None = None,
    environ: dict[str, str] | None = None,
    **options: Any,
) -> tuple[front_checks.Report, Output]:
    out = Output()
    variables = {**ENVIRON, "PROD_NESTED_POLICY_REHEARSAL": "passed"} if environ is None else environ
    kwargs: dict[str, Any] = {"aws_root": aws_root} if aws_root else {}
    report = front_checks.run_checks(
        env, factory, environ=variables, masker=Masker(out), clock=lambda: NOON, **kwargs, **options
    )
    return report, out


# -- the whole run -----------------------------------------------------------------------------------


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_a_ready_account_passes_every_check(env: str, aws_tree: Path) -> None:
    factory = world(iam=Iam(), ssm=Ssm())
    report, _ = run(factory, env, aws_tree, deploy=True, require_secrets=True)
    assert report.failures == []
    assert {"artifacts bucket", "ALB log bucket"} <= set(report.passed)
    assert ("prod gates" in report.passed) == (env == "prod")


def test_destroy_mode_does_not_need_cognito_values_nor_the_certificate(aws_tree: Path) -> None:
    environ = {name: value for name, value in ENVIRON.items() if not name.startswith("COGNITO_")}
    report, _ = run(world(), "dev", aws_tree, environ=environ, require_secrets=True)
    assert report.failures == []
    assert "certificate" not in report.passed


def test_the_boundary_arn_is_built_from_the_verified_account_and_the_parameter_file(aws_tree: Path) -> None:
    iam = Iam()
    run(world(iam=iam), "dev", aws_tree)
    assert iam.arns == [f"arn:aws:iam::{FAKE_ACCOUNT}:policy/{BOUNDARY}"]


def test_every_check_runs_after_a_failure(aws_tree: Path) -> None:
    factory = world(iam=Iam("NoSuchEntity"), acm=Acm("PENDING_VALIDATION"))
    report, _ = run(factory, "dev", aws_tree, environ={**ENVIRON, "COGNITO_APP_CLIENT_ID": ""}, deploy=True)
    assert len(report.failures) == 3
    assert "reserved names" in report.passed


def test_no_value_reaches_a_message_or_stays_unmasked(aws_tree: Path) -> None:
    factory = world(iam=Iam("AccessDenied"), s3=S3(head_error="403"))
    report, out = run(factory, "dev", aws_tree, deploy=True, require_secrets=True)
    text = "\n".join([*report.failures, *report.passed])
    for value in (FAKE_ACCOUNT, BUCKET, CERT_ARN, POOL, CLIENT, ROLE):
        assert value not in text
    masked = {line.removeprefix("::add-mask::") for line in out.lines}
    assert {FAKE_ACCOUNT, BUCKET, CERT_ARN, POOL, CLIENT, ROLE, ORIGIN, HOST} <= masked


def test_an_unknown_identity_stops_the_account_dependent_checks(aws_tree: Path) -> None:
    report, _ = run(world(sts=Sts(error="ExpiredToken")), "dev", aws_tree)
    assert report.failures == ["cannot verify the caller identity (ClientError)"]
    assert "IAC_TOOL" in report.passed


# -- single checks -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "env", "ok"),
    [("", "prod", True), (" cloudformation ", "prod", True), ("terraform", "dev", True), ("terraform", "prod", False)]
    + [("cdk", "dev", False)],
)
def test_iac_tool(value: str, env: str, ok: bool) -> None:
    if ok:
        front_checks.check_iac_tool({"IAC_TOOL": value}, env)
    else:
        with pytest.raises(front_checks.FrontCheckError, match="must be cloudformation") as caught:
            front_checks.check_iac_tool({"IAC_TOOL": value}, env)
        assert "cdk" not in str(caught.value)


def test_terraform_refuses_while_a_cloudformation_stack_exists(aws_tree: Path) -> None:
    environ = {**ENVIRON, "IAC_TOOL": "terraform"}
    report, _ = run(world(), "dev", aws_tree, environ=environ)
    assert report.failures == []
    report, _ = run(world(cloudformation=Stacks({APP})), "dev", aws_tree, environ=environ)
    assert any("CloudFormation stacks of dev exist" in message for message in report.failures)


def test_secrets_present_names_only_the_empty_ones() -> None:
    front_checks.check_secrets_present(ENVIRON)
    with pytest.raises(front_checks.FrontCheckError, match="ROLE_ARN") as caught:
        front_checks.check_secrets_present({"AWS_ACCOUNT_ID": FAKE_ACCOUNT, "ROLE_ARN": " "})
    assert "AWS_ACCOUNT_ID" not in str(caught.value)


@pytest.mark.parametrize("name", ["AWS_ACCOUNT_ID", "ROLE_ARN"])
def test_a_placeholder_secret_is_refused_without_showing_it(name: str) -> None:
    with pytest.raises(front_checks.FrontCheckError, match=f"expected format: {name}$") as caught:
        front_checks.check_secrets_present({**ENVIRON, name: "REPLACE_ME"})
    assert "REPLACE_ME" not in str(caught.value)


def test_a_different_account_is_refused_without_naming_either() -> None:
    front_checks.check_account(FAKE_ACCOUNT, {})
    front_checks.check_account(FAKE_ACCOUNT, ENVIRON)
    with pytest.raises(front_checks.FrontCheckError, match="do not point to the account") as caught:
        front_checks.check_account("999999999999", ENVIRON)
    assert FAKE_ACCOUNT not in str(caught.value)


@pytest.mark.parametrize(
    ("error", "message"),
    [("NoSuchEntity", "owner action: account baseline"), ("AccessDenied", r"\(AccessDenied\)")],
)
def test_boundary_failures(error: str, message: str) -> None:
    with pytest.raises(front_checks.FrontCheckError, match=message):
        front_checks.check_boundary(world(iam=Iam(error)), FAKE_ACCOUNT, BOUNDARY)


def test_boundary_name_needs_parameter(aws_tree: Path) -> None:
    assert front_checks.boundary_name("prod", aws_tree) == "iamp-useast2-baseline-boundary-org"
    path = aws_tree / "cloudformation" / "parameters" / "dev-us-east-2.json"
    data = json.loads(path.read_text())
    del data["Parameters"]["PermissionsBoundaryName"]
    path.write_text(json.dumps(data))
    with pytest.raises(front_checks.FrontCheckError, match="PermissionsBoundaryName"):
        front_checks.boundary_name("dev", aws_tree)
    path.write_text(json.dumps({"Parameters": []}))
    with pytest.raises(front_checks.FrontCheckError, match="no Parameters object"):
        front_checks.boundary_name("dev", aws_tree)


def test_certificate_must_exist_and_be_issued(aws_tree: Path) -> None:
    masker = Masker(Output())
    front_checks.check_certificate("dev", world(), masker, aws_tree)
    with pytest.raises(front_checks.FrontCheckError, match="not ISSUED"):
        front_checks.check_certificate("dev", world(acm=Acm("PENDING_VALIDATION")), masker, aws_tree)
    with pytest.raises(front_checks.FrontCheckError, match="shared-resources for dev"):
        front_checks.check_certificate("dev", world(ssm=FakeSsm()), masker, aws_tree)
    with pytest.raises(front_checks.FrontCheckError, match=r"\(AccessDenied\)"):
        front_checks.check_certificate(
            "dev", world(ssm=FakeSsm(errors={"/oecalc/dev/api-certificate-arn": "AccessDenied"})), masker, aws_tree
        )
    with pytest.raises(
        front_checks.FrontCheckError, match="cannot read the certificate \\(ResourceNotFoundException\\)"
    ):
        front_checks.check_certificate("dev", world(acm=Acm(error="ResourceNotFoundException")), masker, aws_tree)


def test_certificate_parameter_missing_from_the_registry(aws_tree: Path) -> None:
    path = aws_tree / "cloudformation" / "templates" / "stacks.json"
    registry = json.loads(path.read_text())
    registry["certificateParameter"] = {}
    path.write_text(json.dumps(registry))
    with pytest.raises(front_checks.FrontCheckError, match="certificateParameter of dev"):
        front_checks.check_certificate("dev", world(), Masker(Output()), aws_tree)


def test_cognito_and_deploy_variables_are_masked_and_named_when_missing() -> None:
    out = Output()
    masker = Masker(out)
    front_checks.check_cognito(ENVIRON, masker)
    assert f"::add-mask::{POOL}" in out.lines
    with pytest.raises(front_checks.FrontCheckError, match="COGNITO_USER_POOL_ID") as caught:
        front_checks.check_cognito({**ENVIRON, "COGNITO_USER_POOL_ID": ""}, masker)
    assert CLIENT not in str(caught.value)
    front_checks.check_deploy_variables(ENVIRON, masker)
    with pytest.raises(front_checks.FrontCheckError, match="API_HOST_NAME"):
        front_checks.check_deploy_variables({**ENVIRON, "API_HOST_NAME": " "}, masker)


# -- artifacts bucket --------------------------------------------------------------------------------


def test_the_artifacts_bucket_is_checked_for_owner_and_region() -> None:
    s3 = S3()
    parameter = "/addons/org/sam-artifacts/bucket-name"
    front_checks.check_addons_bucket(world(s3=s3), FAKE_ACCOUNT, parameter, Masker(Output()))
    assert s3.head_calls == [{"Bucket": BUCKET, "ExpectedBucketOwner": FAKE_ACCOUNT}]


@pytest.mark.parametrize(
    ("clients", "message"),
    [
        ({"s3": S3(head_error="403")}, "head-bucket with the expected owner failed"),
        ({"s3": S3(location="eu-west-1")}, "bucket Region is not us-east-2"),
        ({"s3": S3(location=None)}, "bucket Region is not us-east-2"),
        ({"s3": S3(location_error=True)}, "cannot read the bucket Region"),
        ({"ssm": FakeSsm()}, r"cannot be read \(ParameterNotFound\)"),
        ({"ssm": FakeSsm({"/addons/org/sam-artifacts/bucket-name": " "})}, "is empty"),
    ],
)
def test_artifacts_bucket_failures(clients: dict[str, Any], message: str) -> None:
    with pytest.raises(front_checks.FrontCheckError, match=message) as caught:
        front_checks.check_addons_bucket(
            world(**clients), FAKE_ACCOUNT, "/addons/org/sam-artifacts/bucket-name", Masker(Output())
        )
    assert "owner action: account add-ons" in str(caught.value)
    assert BUCKET not in str(caught.value)


# -- reserved names ----------------------------------------------------------------------------------


def test_free_names_pass_and_existing_roots_skip_their_names(aws_tree: Path) -> None:
    front_checks.check_names_free("dev", world(), aws_tree)
    taken = world(
        kms=Kms([ALIAS]),
        ssm=Ssm({DNS_PARAMETER: "x"}),
        cloudformation=Stacks({FOUNDATION, APP}),
    )
    front_checks.check_names_free("dev", taken, aws_tree)
    assert ("kms", REGION) not in taken.requested


def test_taken_names_stop_the_first_deploy_and_are_listed(aws_tree: Path) -> None:
    taken = world(kms=Kms(["alias/other", ALIAS], per_page=1), ssm=Ssm({DNS_PARAMETER: "x", ZONE_PARAMETER: "y"}))
    with pytest.raises(front_checks.FrontCheckError, match="names already exist") as caught:
        front_checks.check_names_free("dev", taken, aws_tree)
    message = str(caught.value)
    assert f"alias {ALIAS}" in message
    assert f"parameter {DNS_PARAMETER}" in message
    assert f"parameter {ZONE_PARAMETER}" in message


def test_failures_while_listing_the_names_are_named(aws_tree: Path) -> None:
    with pytest.raises(front_checks.FrontCheckError, match=r"cannot read the stack status \(AccessDenied\)"):
        front_checks.check_names_free("dev", world(cloudformation=Stacks(error="AccessDenied")), aws_tree)
    ssm = Ssm()
    ssm.errors[DNS_PARAMETER] = "AccessDenied"
    with pytest.raises(front_checks.FrontCheckError, match=r"cannot check the reserved names \(AccessDenied\)"):
        front_checks.check_names_free("dev", world(ssm=ssm), aws_tree)


# -- night window and prod gates ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hour", "minute", "blocked"),
    [(21, 49, False), (21, 50, True), (22, 0, True), (22, 9, True), (22, 10, False), (12, 0, False)],
)
def test_dev_refuses_to_start_around_the_nat_shutdown(hour: int, minute: int, blocked: bool) -> None:
    clock = datetime(2026, 12, 15, tzinfo=ZoneInfo("America/Panama")).replace(hour=hour, minute=minute)
    if blocked:
        with pytest.raises(front_checks.FrontCheckError, match="nightly NAT shutdown"):
            front_checks.check_night_window("dev", lambda: clock)
    else:
        front_checks.check_night_window("dev", lambda: clock)


def test_prod_ignores_the_night_window() -> None:
    front_checks.check_night_window("prod", lambda: NIGHT)


def test_prod_needs_the_rehearsal_record() -> None:
    front_checks.check_prod_gates({"PROD_NESTED_POLICY_REHEARSAL": "passed"})
    with pytest.raises(front_checks.FrontCheckError, match="PROD_NESTED_POLICY_REHEARSAL is not"):
        front_checks.check_prod_gates({"PROD_NESTED_POLICY_REHEARSAL": " "})


def test_run_checks_in_prod_without_the_rehearsal_fails_that_check_only(aws_tree: Path) -> None:
    report, _ = run(world(), "prod", aws_tree, environ=ENVIRON)
    assert len(report.failures) == 1
    assert "PROD_NESTED_POLICY_REHEARSAL" in report.failures[0]


# -- registry errors and the command line ------------------------------------------------------------


def test_an_environment_missing_from_the_registry_is_a_failure(aws_tree: Path) -> None:
    path = aws_tree / "cloudformation" / "templates" / "stacks.json"
    registry = json.loads(path.read_text())
    del registry["environments"]["dev"]
    path.write_text(json.dumps(registry))
    report, _ = run(world(), "dev", aws_tree)
    assert any("not in the stack registry" in message for message in report.failures)


def test_main_exit_codes_and_output(aws_tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = front_checks.main(
        ["--env", "dev", "--deploy"], world(), environ=ENVIRON, aws_root=aws_tree, clock=lambda: NOON
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "front check certificate: ok" in out
    assert BUCKET not in "\n".join(line for line in out.splitlines() if not line.startswith("::add-mask::"))


def test_main_failure_prints_masked_errors_and_returns_one(aws_tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = front_checks.main(
        ["--env", "dev"],
        world(iam=Iam("NoSuchEntity")),
        environ=ENVIRON,
        aws_root=aws_tree,
        clock=lambda: NIGHT,
    )
    err = capsys.readouterr().err
    assert code == 1
    assert "::error::owner action: account baseline" in err


def test_main_bad_arguments_return_two_and_help_zero(aws_tree: Path) -> None:
    assert front_checks.main(["--env", "staging"], aws_root=aws_tree) == 2
    assert front_checks.main(["--help"], aws_root=aws_tree) == 0


def test_main_reports_a_broken_registry_with_one(aws_tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (aws_tree / "cloudformation" / "templates" / "stacks.json").write_text("[]")
    code = front_checks.main(["--env", "dev", "--deploy"], world(), environ=ENVIRON, aws_root=aws_tree)
    assert code == 1
    assert "::error::" in capsys.readouterr().err


def test_a_broken_registry_is_a_script_error_for_the_helpers(aws_tree: Path) -> None:
    (aws_tree / "cloudformation" / "templates" / "stacks.json").write_text("[]")
    with pytest.raises(ScriptError):
        front_checks.check_names_free("dev", world(), aws_tree)
