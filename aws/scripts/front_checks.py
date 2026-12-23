#!/usr/bin/env python3
"""Read-only front checks of the deploy and destroy workflows (R11). Nothing is created or changed.

    python aws/scripts/front_checks.py --env dev|prod [--deploy] [--require-secrets] [--profile P]

Always: (1) `IAC_TOOL` is unset, `cloudformation` or `terraform` (dev; then, instead of (6), the CloudFormation roots
must not exist); (2) the verified account equals `AWS_ACCOUNT_ID` when that variable is set; (3) the baseline
permissions boundary policy exists; (4) the API certificate named by SSM exists and is ISSUED; (5) the Cognito values
are present in the environment (`COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`: presence only, never printed); (6)
the names of `mustNotExist` are free, checked only while the root stack that creates them does not exist; (7) dev: no
start between 21:50 and 22:10 America/Panama (the NAT gateway goes off at 22:00); (8) prod: the nested stack policy
rehearsal is recorded (`PROD_NESTED_POLICY_REHEARSAL`).
`--deploy` (absent in destroy mode, which skips checks (4) and (5)): the SAM artifacts bucket and the shared load
balancer log bucket named by SSM resolve, belong to the verified account and live in
us-east-2, and `ALLOWED_ORIGIN` and `API_HOST_NAME` are present. `--require-secrets`: `ROLE_ARN` and
`AWS_ACCOUNT_ID` are set and well formed. Every check runs even after a failure; exit code 0 when every check passes,
1 otherwise.

No message holds an account id, an ARN, a bucket name, a log group name or a Cognito value: values are masked
before use.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from iac_common import (
    AWS_ROOT,
    ENVIRONMENTS,
    NAT_TIME_ZONE,
    NAT_WINDOW,
    ClientFactory,
    ScriptError,
    aws_error,
    environment_entry,
    error_code,
    in_night_window,
    make_client_factory,
    print_line,
    read_json_object,
    read_registry,
    redact,
    require_environment,
    root_stack_name,
)
from mask import Masker

BUCKET_REGION = "us-east-2"
ADDONS_ACTION = "owner action: account add-ons"
BASELINE_ACTION = "owner action: account baseline"
COGNITO_VARIABLES = ("COGNITO_USER_POOL_ID", "COGNITO_APP_CLIENT_ID")
DEPLOY_VARIABLES = ("ALLOWED_ORIGIN", "API_HOST_NAME")
SECRET_FORMATS = {
    "ROLE_ARN": re.compile(r"arn:aws[a-z-]*:iam::[0-9]{12}:role/[\w+=,.@/-]+"),
    "AWS_ACCOUNT_ID": re.compile(r"[0-9]{12}"),
}

Clock = Callable[[], datetime]


class FrontCheckError(Exception):
    """A front check failed; the message names the next step."""


@dataclass
class Report:
    """Outcome of all the checks: names of the passed ones and failure messages."""

    passed: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)


def _entry(env: str, aws_root: Path) -> dict[str, Any]:
    try:
        return environment_entry(read_registry(aws_root), env)
    except ScriptError as exc:
        raise FrontCheckError(str(exc)) from exc


def _parameters(env: str, aws_root: Path) -> dict[str, Any]:
    entry = _entry(env, aws_root)
    path = aws_root / "cloudformation" / str(entry["parameters"])
    parameters = read_json_object(path, "parameter file").get("Parameters")
    if not isinstance(parameters, dict):
        raise FrontCheckError(f"{path.name}: no Parameters object")
    return parameters


def boundary_name(env: str, aws_root: Path = AWS_ROOT) -> str:
    """The baseline permissions boundary policy name, read from PermissionsBoundaryName of the parameter file."""
    name = _parameters(env, aws_root).get("PermissionsBoundaryName")
    if not isinstance(name, str) or not name:
        raise FrontCheckError("PermissionsBoundaryName must be a non-empty string in the parameter file")
    return name


def uses_terraform(environ: Mapping[str, str]) -> bool:
    return environ.get("IAC_TOOL", "").strip() == "terraform"


def check_iac_tool(environ: Mapping[str, str], env: str) -> None:
    """IAC_TOOL unset (the default), `cloudformation`, or `terraform` in dev; the value is never shown."""
    if environ.get("IAC_TOOL", "").strip() in ("", "cloudformation"):
        return
    if not (uses_terraform(environ) and env == "dev"):
        raise FrontCheckError("IAC_TOOL must be cloudformation, or terraform in dev only")


def check_no_stacks(env: str, factory: ClientFactory, aws_root: Path) -> None:
    """Terraform: the two roots of the CloudFormation version must not exist (they use the same names)."""
    entry = _entry(env, aws_root)
    cfn = factory("cloudformation", str(entry["region"]))
    names = [root_stack_name(entry, kind) for kind in ("foundation", "app")]
    found = [name for name in names if _stack_exists(cfn, name)]
    if found:
        raise FrontCheckError(
            f"CloudFormation stacks of {env} exist: {', '.join(found)}. Destroy them with IAC_TOOL unset first"
        )


def check_secrets_present(environ: Mapping[str, str]) -> None:
    """ROLE_ARN and AWS_ACCOUNT_ID are set and well formed; only the names are listed."""
    values = {name: environ.get(name, "").strip() for name in SECRET_FORMATS}
    empty = [name for name, value in values.items() if not value]
    if empty:
        raise FrontCheckError(f"empty or missing secrets: {', '.join(empty)}; pass them by name from the caller")
    malformed = [name for name, value in values.items() if not SECRET_FORMATS[name].fullmatch(value)]
    if malformed:
        raise FrontCheckError(f"secrets not in the expected format: {', '.join(malformed)}")


def verified_account(factory: ClientFactory, masker: Masker) -> str:
    """The account of the credentials, masked at once."""
    try:
        account = str(factory("sts", BUCKET_REGION).get_caller_identity()["Account"])
    except (ClientError, BotoCoreError, KeyError) as exc:
        raise FrontCheckError(f"cannot verify the caller identity ({type(exc).__name__})") from exc
    masker.mask(account, always=True)
    return account


def check_account(account: str, environ: Mapping[str, str]) -> None:
    """The verified account equals AWS_ACCOUNT_ID when that is given."""
    expected = environ.get("AWS_ACCOUNT_ID", "").strip()
    if expected and expected != account:
        raise FrontCheckError("the credentials do not point to the account configured for this environment")


def check_boundary(factory: ClientFactory, account: str, name: str) -> None:
    """The baseline permissions boundary policy exists (ARN built from the verified account)."""
    arn = f"arn:aws:iam::{account}:policy/{name}"
    try:
        factory("iam", BUCKET_REGION).get_policy(PolicyArn=arn)
    except ClientError as exc:
        if error_code(exc) == "NoSuchEntity":
            raise FrontCheckError(
                f"{BASELINE_ACTION}: the permissions boundary policy {name} does not exist in this account"
            ) from exc
        raise FrontCheckError(f"cannot read the permissions boundary ({error_code(exc)})") from exc
    except BotoCoreError as exc:
        raise FrontCheckError(f"cannot read the permissions boundary ({type(exc).__name__})") from exc


def check_certificate(env: str, factory: ClientFactory, masker: Masker, aws_root: Path) -> None:
    """The certificate named by SSM exists and is ISSUED."""
    registry = read_registry(aws_root)
    region = str(_entry(env, aws_root)["region"])
    name = (registry.get("certificateParameter") or {}).get(env)
    if not name:
        raise FrontCheckError(f"certificateParameter of {env} is missing in the stack registry")
    action = f"owner action: apply shared-resources for {env}"
    try:
        arn = str(factory("ssm", region).get_parameter(Name=name)["Parameter"]["Value"]).strip()
    except ClientError as exc:
        if error_code(exc) == "ParameterNotFound":
            raise FrontCheckError(f"{action}: the certificate parameter {name} does not exist") from exc
        raise FrontCheckError(f"cannot read the certificate parameter ({error_code(exc)})") from exc
    except (BotoCoreError, KeyError) as exc:
        raise FrontCheckError(f"cannot read the certificate parameter ({type(exc).__name__})") from exc
    masker.mask(arn, always=True)
    try:
        status = factory("acm", region).describe_certificate(CertificateArn=arn)["Certificate"]["Status"]
    except (ClientError, BotoCoreError, KeyError) as exc:
        label = aws_error(exc) if isinstance(exc, ClientError | BotoCoreError) else "KeyError"
        raise FrontCheckError(f"cannot read the certificate ({label})") from exc
    if status != "ISSUED":
        raise FrontCheckError(f"{action}: the certificate is not ISSUED (status {status})")


def _present(environ: Mapping[str, str], names: Sequence[str], masker: Masker) -> None:
    values = {name: environ.get(name, "").strip() for name in names}
    masker.mask_many(values.values(), always=True)
    empty = [name for name, value in values.items() if not value]
    if empty:
        raise FrontCheckError(f"empty or missing variables: {', '.join(empty)}")


def check_cognito(environ: Mapping[str, str], masker: Masker) -> None:
    """Both Cognito values are present; values are masked and never printed."""
    _present(environ, COGNITO_VARIABLES, masker)


def check_deploy_variables(environ: Mapping[str, str], masker: Masker) -> None:
    """The allowed origin and the shared API host name are present (deploy only)."""
    _present(environ, DEPLOY_VARIABLES, masker)


def _bucket_problem(factory: ClientFactory, account: str, bucket: str) -> str | None:
    s3 = factory("s3", BUCKET_REGION)
    try:
        s3.head_bucket(Bucket=bucket, ExpectedBucketOwner=account)
    except (ClientError, BotoCoreError) as exc:
        return f"head-bucket with the expected owner failed ({aws_error(exc)})"
    try:
        location = s3.get_bucket_location(Bucket=bucket).get("LocationConstraint")
    except (ClientError, BotoCoreError) as exc:
        return f"cannot read the bucket Region ({aws_error(exc)})"
    if location != BUCKET_REGION:
        return f"the bucket Region is not {BUCKET_REGION}"
    return None


def check_addons_bucket(factory: ClientFactory, account: str, parameter: str, masker: Masker) -> None:
    """A bucket of the account add-ons named by SSM (the name is masked and never printed)."""
    try:
        bucket = str(factory("ssm", BUCKET_REGION).get_parameter(Name=parameter)["Parameter"]["Value"]).strip()
    except (ClientError, BotoCoreError, KeyError) as exc:
        label = aws_error(exc) if isinstance(exc, ClientError | BotoCoreError) else "KeyError"
        raise FrontCheckError(f"{ADDONS_ACTION}: SSM parameter {parameter} cannot be read ({label})") from exc
    if not bucket:
        raise FrontCheckError(f"{ADDONS_ACTION}: SSM parameter {parameter} is empty")
    masker.mask(bucket, always=True)
    problem = _bucket_problem(factory, account, bucket)
    if problem:
        raise FrontCheckError(f"{ADDONS_ACTION}: {problem}")


def _stack_exists(cfn: Any, name: str) -> bool:
    try:
        cfn.describe_stacks(StackName=name)
    except ClientError as exc:
        if error_code(exc) == "ValidationError" and "does not exist" in str(exc):
            return False
        raise FrontCheckError(f"cannot read the stack status ({error_code(exc)})") from exc
    return True


def _alias_exists(kms: Any, alias: str) -> bool:
    token: str | None = None
    while True:
        page = kms.list_aliases(**({"Marker": token} if token else {}))
        if any(item.get("AliasName") == alias for item in page.get("Aliases", [])):
            return True
        if not page.get("Truncated"):
            return False
        token = page.get("NextMarker")


def _parameter_exists(ssm: Any, name: str) -> bool:
    try:
        ssm.get_parameter(Name=name)
    except ClientError as exc:
        if error_code(exc) == "ParameterNotFound":
            return False
        raise
    return True


def check_names_free(env: str, factory: ClientFactory, aws_root: Path) -> None:
    """The mustNotExist names are absent; a root that exists already owns its names, so it is skipped."""
    registry = read_registry(aws_root)
    entry = _entry(env, aws_root)
    region = str(entry["region"])
    names = (registry.get("mustNotExist") or {}).get(env) or {}
    cfn = factory("cloudformation", region)
    found: list[str] = []
    try:
        if not _stack_exists(cfn, root_stack_name(entry, "foundation")):
            kms = factory("kms", region)
            found += [f"alias {n}" for n in names.get("kmsAliases", []) if _alias_exists(kms, n)]
        if not _stack_exists(cfn, root_stack_name(entry, "app")):
            ssm = factory("ssm", region)
            found += [f"parameter {n}" for n in names.get("ssmParameters", []) if _parameter_exists(ssm, n)]
    except ClientError as exc:
        raise FrontCheckError(f"cannot check the reserved names ({error_code(exc)})") from exc
    except (BotoCoreError, ScriptError) as exc:
        raise FrontCheckError(f"cannot check the reserved names ({type(exc).__name__})") from exc
    if found:
        raise FrontCheckError(
            f"names already exist, stop: {', '.join(found)}. Remove them (or wait for the deletion window) "
            "before the first deploy of this environment; nothing was changed"
        )


def check_night_window(env: str, clock: Clock) -> None:
    """Dev only: refuse to start between 21:50 and 22:10 America/Panama (the NAT gateway goes off at 22:00)."""
    if env != "dev":
        return
    if in_night_window(clock()):
        raise FrontCheckError(
            f"the run would meet the nightly NAT shutdown (22:00 {NAT_TIME_ZONE}): start it before "
            f"{NAT_WINDOW[0]:%H:%M} or after {NAT_WINDOW[1]:%H:%M}"
        )


def check_prod_gates(environ: Mapping[str, str]) -> None:
    """Prod only: the nested stack policy rehearsal in dev is recorded (R15)."""
    if environ.get("PROD_NESTED_POLICY_REHEARSAL", "").strip() != "passed":
        raise FrontCheckError("PROD_NESTED_POLICY_REHEARSAL is not 'passed': run check-nested-policy in dev first")


def _now() -> datetime:
    return datetime.now(UTC)


def run_checks(
    env: str,
    factory: ClientFactory,
    *,
    environ: Mapping[str, str],
    masker: Masker,
    deploy: bool = False,
    require_secrets: bool = False,
    aws_root: Path = AWS_ROOT,
    clock: Clock = _now,
) -> Report:
    """Run every check; each one runs even after a failure."""
    report = Report()

    def attempt(label: str, check: Callable[[], object]) -> None:
        try:
            check()
        except (FrontCheckError, ScriptError) as exc:
            report.failures.append(str(exc))
        except (ClientError, BotoCoreError) as exc:
            report.failures.append(f"{label}: AWS call failed ({aws_error(exc)})")
        else:
            report.passed.append(label)

    masker.mask_many(
        (environ.get(name, "") for name in ("ROLE_ARN", "AWS_ACCOUNT_ID", *COGNITO_VARIABLES, *DEPLOY_VARIABLES)),
        always=True,
    )
    attempt("IAC_TOOL", lambda: check_iac_tool(environ, env))
    if require_secrets:
        attempt("secrets present", lambda: check_secrets_present(environ))
    if deploy:
        attempt("cognito values", lambda: check_cognito(environ, masker))
        attempt("deploy variables", lambda: check_deploy_variables(environ, masker))
    attempt("night window", lambda: check_night_window(env, clock))
    if env == "prod":
        attempt("prod gates", lambda: check_prod_gates(environ))
    try:
        account = verified_account(factory, masker)
        boundary = boundary_name(env, aws_root)
    except (FrontCheckError, ScriptError) as exc:
        report.failures.append(str(exc))
        return report
    attempt("account", lambda: check_account(account, environ))
    attempt("permissions boundary", lambda: check_boundary(factory, account, boundary))
    if deploy:
        attempt("certificate", lambda: check_certificate(env, factory, masker, aws_root))
    if uses_terraform(environ):
        # The names belong to the Terraform state after the first apply; only the other tool is excluded.
        attempt("no CloudFormation stacks", lambda: check_no_stacks(env, factory, aws_root))
    else:
        attempt("reserved names", lambda: check_names_free(env, factory, aws_root))
    if deploy:
        registry = read_registry(aws_root)
        buckets = {"artifacts bucket": "artifactsBucketParameter", "ALB log bucket": "albAccessLogsBucketParameter"}
        for label, key in buckets.items():
            parameter = str(registry[key])
            attempt(label, partial(check_addons_bucket, factory, account, parameter, masker))
    return report


def main(
    argv: Sequence[str] | None = None,
    factory: ClientFactory | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    aws_root: Path = AWS_ROOT,
    clock: Clock = _now,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS)
    parser.add_argument("--deploy", action="store_true", help="also check the add-ons buckets and the deploy variables")
    parser.add_argument("--require-secrets", action="store_true", help="ROLE_ARN and AWS_ACCOUNT_ID must be set")
    parser.add_argument("--profile")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    variables = os.environ if environ is None else environ
    masker = Masker(print_line)
    try:
        require_environment(args.env)
        report = run_checks(
            args.env,
            factory or make_client_factory(args.profile),
            environ=variables,
            masker=masker,
            deploy=args.deploy,
            require_secrets=args.require_secrets,
            aws_root=aws_root,
            clock=clock,
        )
    except (ScriptError, KeyError) as exc:
        print(f"::error::{redact(masker.scrub(str(exc)))}", file=sys.stderr)
        return 1
    for label in report.passed:
        print(f"front check {label}: ok")
    for message in report.failures:
        print(f"::error::{redact(masker.scrub(message))}", file=sys.stderr)
    return 1 if report.failures else 0


if __name__ == "__main__":
    sys.exit(main())
