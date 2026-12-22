"""Assembly of the parameters and stack tags of one root stack (foundation or app).

Static values and tags come from `cloudformation/parameters/<env>-us-east-2.json`, one file for both roots: each root
receives only the keys its template declares (CloudFormation refuses an undeclared key). Run-time values come from the
environment (`SUPPORT_EMAIL`, `ALLOWED_ORIGIN`, `COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`) or from the caller
(`RunValues`: artifacts bucket, bundle key and SHA-256). The app root also receives the foundation root outputs as
typed parameters (same names) and the regional web ACL ARN when the registry names an SSM parameter for it.

Every value that holds an id or an address is masked before it is used. Every refusal names a variable, a
parameter or an error code, never a value.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from iac_common import (
    AWS_ROOT,
    ROOTS,
    ClientFactory,
    ScriptError,
    environment_entry,
    error_code,
    load_template,
    read_json_object,
    read_registry,
)
from mask import Masker

COGNITO_VALUES = {"COGNITO_USER_POOL_ID": "CognitoUserPoolId", "COGNITO_APP_CLIENT_ID": "CognitoAppClientId"}
ORIGIN_VARIABLE = "ALLOWED_ORIGIN"
REQUIRED_TAGS = ("team-owner", "project-name", "app-name", "repo-name", "env-type")
WEB_ACL_ARN = re.compile(r"^arn:aws:wafv2:us-east-2:[0-9]{12}:regional/webacl/.+$")
BUNDLE_KEY = re.compile(r"^[A-Za-z0-9._/-]{1,512}$")
BUNDLE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
EMAIL_ADDRESS = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")  # AllowedPattern of SupportEmail
NO_WAF_SUMMARY = "prod without a web ACL (no regional web ACL published)"


@dataclass(frozen=True)
class RunValues:
    """Values the deploy run produces before the change set: artifacts bucket and bundle."""

    artifacts_bucket: str = field(default="", repr=False)
    bundle_key: str = ""
    bundle_sha256: str = ""


@dataclass(frozen=True)
class Assembly:
    """Parameters and tags for a root change set, and lines for the job summary (never values)."""

    parameters: dict[str, str]
    tags: dict[str, str]
    summary: list[str]


def declared_parameters(template: Path) -> dict[str, bool]:
    """Parameter name -> True when the template gives it a default, for every parameter the root declares."""
    parameters = load_template(template).get("Parameters") or {}
    return {str(name): isinstance(spec, dict) and "Default" in spec for name, spec in parameters.items()}


def _samconfig_region(root: Path, env: str) -> str:
    try:
        data = tomllib.loads((root / "samconfig.toml").read_text(encoding="utf-8"))
        return str(data[env]["global"]["parameters"]["region"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ScriptError(f"cannot read the region of {env} from samconfig.toml") from exc


def _check_region(environ: Mapping[str, str], root: Path, env: str, region_code: str) -> None:
    runner_region = environ.get("AWS_REGION", "").strip()
    if not runner_region:
        raise ScriptError("AWS_REGION is empty")
    if runner_region != _samconfig_region(root, env):
        raise ScriptError("region mismatch: AWS_REGION differs from the samconfig.toml region")
    if runner_region.replace("-", "") != region_code:
        raise ScriptError("region mismatch: AWS_REGION differs from RegionCode")


def _tags(parameter_file: Mapping[str, Any], env: str) -> dict[str, str]:
    tags = parameter_file.get("Tags")
    if not isinstance(tags, dict):
        raise ScriptError("the parameter file has no Tags object")
    missing = [name for name in REQUIRED_TAGS if not tags.get(name)]
    if missing:
        raise ScriptError(f"missing tags: {', '.join(missing)}")
    if tags["env-type"] != env:
        raise ScriptError(f"tag env-type must be {env}")
    return {name: str(value) for name, value in tags.items()}


def _web_acl_arn(
    env: str, registry: Mapping[str, Any], factory: ClientFactory, masker: Masker, region: str
) -> tuple[str, list[str]]:
    """The regional web ACL ARN, or empty (with a summary line in prod) when none is published."""
    name = (registry.get("webAclArnParameter") or {}).get(env) or ""
    if not name:
        return "", ([NO_WAF_SUMMARY] if env == "prod" else [])
    try:
        value = str(factory("ssm", region).get_parameter(Name=name)["Parameter"]["Value"])
    except ClientError as exc:
        if error_code(exc) == "ParameterNotFound":
            return "", ([NO_WAF_SUMMARY] if env == "prod" else [])
        raise ScriptError(f"cannot read WebAclArn: {error_code(exc) or 'ClientError'}") from exc
    except (BotoCoreError, KeyError) as exc:
        raise ScriptError(f"cannot read WebAclArn: {type(exc).__name__}") from exc
    masker.mask(value, always=True)
    if not WEB_ACL_ARN.match(value):
        raise ScriptError("WebAclArn is not a regional web ACL ARN of us-east-2")
    return value, []


def _bucket(values: RunValues, masker: Masker) -> str:
    masker.mask(values.artifacts_bucket, always=True)
    if not values.artifacts_bucket:
        raise ScriptError("the artifacts bucket name is not available")
    return values.artifacts_bucket


def _foundation_runtime(environ: Mapping[str, str], masker: Masker, values: RunValues) -> dict[str, str]:
    email = environ.get("SUPPORT_EMAIL", "").strip()
    masker.mask(email, always=True)
    if not email:
        raise ScriptError("empty or missing: SUPPORT_EMAIL")
    if not EMAIL_ADDRESS.fullmatch(email):
        raise ScriptError("SUPPORT_EMAIL is not an e-mail address")
    return {"SupportEmail": email, "ArtifactsBucketName": _bucket(values, masker)}


def _check_bundle(values: RunValues) -> None:
    if not BUNDLE_KEY.match(values.bundle_key):
        raise ScriptError("the bundle key is empty or malformed")
    if not BUNDLE_SHA256.match(values.bundle_sha256):
        raise ScriptError("the bundle SHA-256 is empty or malformed")


def _app_runtime(
    env: str,
    *,
    environ: Mapping[str, str],
    registry: Mapping[str, Any],
    factory: ClientFactory,
    masker: Masker,
    region: str,
    values: RunValues,
    outputs: Mapping[str, str] | None,
) -> tuple[dict[str, str], list[str]]:
    _check_bundle(values)
    if not outputs:
        raise ScriptError("the foundation outputs are not available: the foundation stack does not exist yet")
    variables = {**COGNITO_VALUES, ORIGIN_VARIABLE: "AllowedOrigin"}
    supplied = {parameter: environ.get(variable, "").strip() for variable, parameter in variables.items()}
    masker.mask_many((supplied["CognitoUserPoolId"], supplied["CognitoAppClientId"]), always=True)
    missing = [variable for variable, parameter in variables.items() if not supplied[parameter]]
    if missing:
        raise ScriptError(f"empty or missing: {', '.join(missing)}")
    web_acl, summary = _web_acl_arn(env, registry, factory, masker, region)
    runtime = {
        **supplied,
        "ArtifactsBucketName": _bucket(values, masker),
        "BundleKey": values.bundle_key,
        "BundleSha256": values.bundle_sha256,
        "WebAclArn": web_acl,
    }
    return runtime, summary


def assemble(
    env: str,
    root: str,
    *,
    environ: Mapping[str, str],
    factory: ClientFactory,
    masker: Masker,
    values: RunValues | None = None,
    outputs: Mapping[str, str] | None = None,
    aws_root: Path = AWS_ROOT,
) -> Assembly:
    """Validate the run-time inputs and return the parameters and tags of one root of one environment."""
    values = values or RunValues()
    if root not in ROOTS:
        raise ScriptError(f"unknown root '{root}' (expected one of {', '.join(ROOTS)})")
    # Masks first: whatever happens next, no later line can leak these values.
    masker.mask_many((environ.get(variable, "") for variable in (*COGNITO_VALUES, "SUPPORT_EMAIL")), always=True)
    registry = read_registry(aws_root)
    entry = environment_entry(registry, env)
    cloudformation = aws_root / "cloudformation"
    parameter_file = read_json_object(cloudformation / str(entry["parameters"]), "parameter file")
    file_parameters = parameter_file.get("Parameters")
    if not isinstance(file_parameters, dict):
        raise ScriptError("the parameter file has no Parameters object")
    _check_region(environ, cloudformation, env, str(file_parameters.get("RegionCode")))
    tags = _tags(parameter_file, env)
    template = cloudformation / str((registry.get("roots") or {}).get(root, {}).get("template", ""))
    declared = declared_parameters(template)

    summary: list[str] = []
    if root == "foundation":
        runtime = _foundation_runtime(environ, masker, values)
        handed: dict[str, str] = {}
    else:
        runtime, summary = _app_runtime(
            env,
            environ=environ,
            registry=registry,
            factory=factory,
            masker=masker,
            region=str(entry["region"]),
            values=values,
            outputs=outputs,
        )
        handed = {name: value for name, value in (outputs or {}).items() if name in declared}
        masker.mask_outputs(handed)

    parameters = {name: str(value) for name, value in file_parameters.items() if name in declared}
    parameters.update(handed)
    parameters.update({name: value for name, value in runtime.items() if name in declared})
    absent = sorted(name for name, has_default in declared.items() if name not in parameters and not has_default)
    if absent:
        raise ScriptError(f"parameters without a value for {root}: {', '.join(absent)}")
    return Assembly(parameters=parameters, tags=tags, summary=summary)
