"""Packaging of one built root stack and integrity check of its nested templates.

`package` reads the artifacts bucket name from the SSM name in the stack registry (masked at once) and runs
`sam package` on the output of `cfn_build` with the prefix `<repository>/<env>`. The packaged root goes to
`$RUNNER_TEMP` only: its path is never printed and it is never uploaded as a workflow artifact.

`verify_nested_integrity` compares, for each nested change set of a root change set, the SHA-256 of the
original template CloudFormation holds with the SHA-256 of the object that `sam package` uploaded (read back
from the artifacts bucket through the TemplateURL of the packaged root); on any difference it deletes the
root change set and refuses.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from botocore.exceptions import BotoCoreError, ClientError

from cfn_build import build_dir
from iac_common import (
    AWS_ROOT,
    ClientFactory,
    Runner,
    ScriptError,
    aws_error,
    environment_entry,
    error_code,
    load_template,
    read_registry,
    sam_config_env,
    work_dir,
)
from mask import Masker

OWNER_ACTION = "owner action: account add-ons"
STACK_TYPE = "AWS::CloudFormation::Stack"
MAX_TEMPLATE_BYTES = 1_048_576  # the CloudFormation limit of a template read from S3


@dataclass(frozen=True)
class PackageResult:
    """The packaged root that `sam package` wrote under RUNNER_TEMP."""

    packaged_template: Path
    bucket: str = field(default="", repr=False)


def read_bucket(factory: ClientFactory, masker: Masker, name: str, region: str) -> str:
    """The artifacts bucket name from SSM, masked before anything can print it."""
    try:
        value = str(factory("ssm", region).get_parameter(Name=name)["Parameter"]["Value"]).strip()
    except ClientError as exc:
        if error_code(exc) == "ParameterNotFound":
            raise ScriptError(OWNER_ACTION) from exc
        raise ScriptError(f"cannot read the artifacts bucket: {error_code(exc)}") from exc
    except (BotoCoreError, KeyError) as exc:
        raise ScriptError(f"cannot read the artifacts bucket: {type(exc).__name__}") from exc
    if not value:
        raise ScriptError(OWNER_ACTION)
    masker.mask(value, always=True)
    return value


def package(
    env: str,
    root: str,
    *,
    environ: Mapping[str, str],
    factory: ClientFactory,
    runner: Runner,
    masker: Masker,
    aws_root: Path = AWS_ROOT,
) -> PackageResult:
    """sam package of the built output of one root of one environment."""
    registry = read_registry(aws_root)
    entry = environment_entry(registry, env)
    try:
        bucket_name = str(registry["artifactsBucketParameter"])
        prefix = str(registry["artifactsPrefixPattern"]).format(repository=registry["repository"], env=env)
    except (KeyError, TypeError) as exc:
        raise ScriptError(f"the stack registry lacks {exc}") from exc
    region = str(entry["region"])
    built = build_dir(environ, env, root) / "template.yaml"
    if not built.is_file():
        raise ScriptError("the built template is missing: run the offline build first")

    bucket = read_bucket(factory, masker, bucket_name, region)
    packaged = work_dir(environ, env, root) / "packaged.yaml"
    # The command output is dropped on purpose: it can name the bucket.
    result = runner(
        [
            "sam",
            "package",
            "--template-file",
            str(built),
            "--output-template-file",
            str(packaged),
            "--s3-bucket",
            bucket,
            "--s3-prefix",
            prefix,
            "--region",
            region,
            "--config-file",
            str(aws_root / "cloudformation" / "samconfig.toml"),
            "--config-env",
            sam_config_env(env, root),
        ]
    )
    if result.returncode != 0:
        raise ScriptError(f"sam package of {root} failed (exit {result.returncode})")
    return PackageResult(packaged, bucket)


def _nested_change_sets(cfn: Any, stack_name: str, change_set_name: str) -> dict[str, str]:
    """Logical id -> nested change set id of every nested stack in a root change set.

    DescribeChangeSet takes no IncludeNestedStacks input: a root change set created with it carries the
    nested change set id in `ResourceChange.ChangeSetId` of each `AWS::CloudFormation::Stack` change.
    A stack change that is added or modified without that id cannot be verified and is refused here.
    """
    nested: dict[str, str] = {}
    token: str | None = None
    while True:
        arguments: dict[str, Any] = {"StackName": stack_name, "ChangeSetName": change_set_name}
        if token:
            arguments["NextToken"] = token
        page = cfn.describe_change_set(**arguments)
        for change in page.get("Changes", []):
            resource = change.get("ResourceChange", {})
            if resource.get("ChangeSetId"):
                nested[str(resource["LogicalResourceId"])] = str(resource["ChangeSetId"])
            elif resource.get("ResourceType") == STACK_TYPE and resource.get("Action") in ("Add", "Modify", "Dynamic"):
                raise ScriptError(f"{resource.get('LogicalResourceId')} has no nested change set to verify")
        token = page.get("NextToken")
        if not token:
            return nested


def _refuse(cfn: Any, stack_name: str, change_set_name: str, reason: str) -> ScriptError:
    """Delete the root change set and build the refusal."""
    try:
        cfn.delete_change_set(StackName=stack_name, ChangeSetName=change_set_name)
    except (ClientError, BotoCoreError) as exc:
        return ScriptError(f"{reason}; the change set could not be deleted ({aws_error(exc)})")
    return ScriptError(f"{reason}; the change set was deleted")


_PATH_STYLE_HOST = re.compile(r"^s3[.-][a-z0-9.-]*amazonaws\.com(\.cn)?$|^s3\.amazonaws\.com$")
_VIRTUAL_HOST = re.compile(
    r"^(?P<bucket>.+?)\.s3[.-][a-z0-9.-]*amazonaws\.com(\.cn)?$|^(?P<plain>.+?)\.s3\.amazonaws\.com$"
)


def parse_s3_url(url: str) -> tuple[str, str]:
    """Bucket and key of an S3 URL in the `s3://`, path-style or virtual-hosted form."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = unquote(parts.path)
    bucket = ""
    key = ""
    if parts.scheme == "s3":
        bucket, key = host, path.lstrip("/")
    elif parts.scheme == "https" and _PATH_STYLE_HOST.match(host):
        bucket, _, key = path.lstrip("/").partition("/")
    elif parts.scheme == "https" and (match := _VIRTUAL_HOST.match(host)):
        bucket, key = match.group("bucket") or match.group("plain"), path.lstrip("/")
    if not bucket or not key:
        raise ScriptError("a nested TemplateURL is not an S3 URL")
    return bucket, key


def packaged_nested_urls(packaged_template: Path) -> dict[str, str]:
    """Logical id -> TemplateURL of every nested stack of the packaged root template."""
    document = load_template(packaged_template)
    resources = document.get("Resources")
    if not isinstance(resources, dict):
        raise ScriptError("the packaged template has no Resources")
    urls: dict[str, str] = {}
    for logical_id, resource in resources.items():
        if isinstance(resource, dict) and resource.get("Type") == STACK_TYPE:
            url = (resource.get("Properties") or {}).get("TemplateURL")
            if not isinstance(url, str):
                raise ScriptError(f"{logical_id} has no S3 TemplateURL in the packaged template")
            urls[str(logical_id)] = url
    return urls


def _digest(data: bytes) -> str:
    """SHA-256 ignoring trailing whitespace, which a service may add or drop when it stores a template."""
    return hashlib.sha256(data.rstrip(b"\r\n \t")).hexdigest()


def _uploaded_digest(s3: Any, logical_id: str, url: str, artifacts_bucket: str | None) -> str:
    """SHA-256 of the object that `sam package` uploaded for a nested stack."""
    bucket, key = parse_s3_url(url)
    if artifacts_bucket is not None and bucket != artifacts_bucket:
        raise ScriptError(f"the template of {logical_id} is not in the artifacts bucket")
    try:
        data = s3.get_object(Bucket=bucket, Key=key)["Body"].read(MAX_TEMPLATE_BYTES + 1)
    except (ClientError, BotoCoreError, KeyError) as exc:
        label = aws_error(exc) if isinstance(exc, ClientError | BotoCoreError) else type(exc).__name__
        raise ScriptError(f"cannot read the uploaded template of {logical_id}: {label}") from exc
    if len(data) > MAX_TEMPLATE_BYTES:
        raise ScriptError(f"the uploaded template of {logical_id} is larger than {MAX_TEMPLATE_BYTES} bytes")
    return _digest(data)


def verify_nested_integrity(
    cfn: Any,
    s3: Any,
    *,
    stack_name: str,
    change_set_name: str,
    packaged_template: Path,
    change_set_type: str,
    bucket: str | None = None,
) -> None:
    """Refuse a root change set whose nested templates differ from what `sam package` uploaded.

    For each nested stack of the packaged root, the object behind its TemplateURL is read from the
    artifacts bucket and hashed; CloudFormation's own copy (`GetTemplate`, stage `Original`, of the
    nested change set) must hash the same. A CREATE change set needs a nested change set for every
    declared nested stack; an UPDATE needs at least one, and none may be undeclared. Any failure
    deletes the root change set. When `bucket` is given, a template stored anywhere else is refused
    before it is read. No bucket, key or URL is ever printed.
    The deploy role needs `s3:GetObject` on the artifacts prefix for this check.
    """
    declared = packaged_nested_urls(packaged_template)
    try:
        found = _nested_change_sets(cfn, stack_name, change_set_name)
    except ScriptError as exc:
        raise _refuse(cfn, stack_name, change_set_name, str(exc)) from exc
    except (ClientError, BotoCoreError) as exc:
        raise ScriptError(f"cannot read the change set: {aws_error(exc)}") from exc
    for logical_id in found:
        if logical_id not in declared:
            raise _refuse(cfn, stack_name, change_set_name, f"{logical_id} is not a nested stack of the package")
    if declared and not found:
        raise _refuse(cfn, stack_name, change_set_name, "no nested change set found for the nested stacks")
    if change_set_type == "CREATE":
        for logical_id in declared:
            if logical_id not in found:
                raise _refuse(cfn, stack_name, change_set_name, f"{logical_id} has no nested change set")
    for logical_id, nested_id in found.items():
        try:
            uploaded = _uploaded_digest(s3, logical_id, declared[logical_id], bucket)
        except ScriptError as exc:
            raise _refuse(cfn, stack_name, change_set_name, str(exc)) from exc
        try:
            body = cfn.get_template(ChangeSetName=nested_id, TemplateStage="Original")["TemplateBody"]
        except (ClientError, BotoCoreError) as exc:
            raise ScriptError(f"cannot read the nested template of {logical_id}: {aws_error(exc)}") from exc
        digest = _digest(body.encode("utf-8")) if isinstance(body, str) else ""
        if digest != uploaded:
            raise _refuse(cfn, stack_name, change_set_name, f"template of {logical_id} differs from the upload")
