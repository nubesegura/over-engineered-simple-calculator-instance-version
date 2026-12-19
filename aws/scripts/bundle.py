#!/usr/bin/env python3
"""Instance bundle: build it with `build_bundle.sh` and upload it to the artifacts bucket (ADR 0004, spec 004 R5).

    python aws/scripts/bundle.py build   --env dev|prod      (no AWS credential)
    python aws/scripts/bundle.py publish --env dev|prod      (build, then upload)

`build` runs `build_bundle.sh` (x86 runner, aarch64 wheels), reads the key, the SHA-256 and the file it prints
and recomputes the SHA-256 of the file. The key must be `<repository>/<env>/<commit>.tar.gz` of the registry.

`publish` reads the artifacts bucket name from the SSM name in the stack registry (masked at once), checks that
the bucket belongs to the caller account and lives in the environment region, and uploads the archive with its
SHA-256 as the S3 checksum. The upload is conditional (`If-None-Match: *`): an existing object with the same key
is left alone when its checksum is the same and refuses the run when it differs, so a bundle that instances may
already read can never change. No bucket name, account id or URL is printed.

Exit codes: 0 done; 1 refused or failed (the message names the cause, never a value).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from cfn_package import read_bucket
from iac_common import (
    AWS_ROOT,
    ClientFactory,
    Emit,
    Runner,
    ScriptError,
    aws_error,
    default_runner,
    environment_entry,
    error_code,
    make_client_factory,
    print_line,
    read_registry,
    redact,
    require_environment,
)
from mask import Masker

SCRIPT = Path("scripts") / "build_bundle.sh"
STDERR_TAIL_LINES = 30
COMMIT = re.compile(r"^[0-9a-f]{40}$")
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
READ_CHUNK = 1024 * 1024
PRECONDITION_FAILED = ("PreconditionFailed", "412")


@dataclass(frozen=True)
class Bundle:
    """A built archive: object key, SHA-256 (lowercase hexadecimal) and the local file."""

    key: str
    sha256: str
    file: Path


def file_sha256(path: Path) -> str:
    """SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(READ_CHUNK):
                digest.update(chunk)
    except OSError as exc:
        raise ScriptError(f"cannot read the bundle file: {type(exc).__name__}") from exc
    return digest.hexdigest()


def _key_prefix(registry: Mapping[str, Any], env: str) -> str:
    try:
        return str(registry["artifactsPrefixPattern"]).format(repository=registry["repository"], env=env)
    except (KeyError, TypeError) as exc:
        raise ScriptError(f"the stack registry lacks {exc}") from exc


def _parse_output(stdout: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in stdout.splitlines():
        name, separator, value = line.partition("=")
        if separator and name in ("BUNDLE_KEY", "BUNDLE_SHA256", "BUNDLE_FILE"):
            values[name] = value.strip()
    missing = [name for name in ("BUNDLE_KEY", "BUNDLE_SHA256", "BUNDLE_FILE") if not values.get(name)]
    if missing:
        raise ScriptError(f"the bundle build did not report {', '.join(missing)}")
    return values


def build(
    env: str,
    *,
    environ: Mapping[str, str],
    runner: Runner,
    emit: Emit,
    aws_root: Path = AWS_ROOT,
) -> Bundle:
    """Run `build_bundle.sh` for one environment and check what it reports against the file and the registry."""
    require_environment(env)
    registry = read_registry(aws_root)
    environment_entry(registry, env)
    command = ["bash", str(aws_root / SCRIPT), env]
    commit = environ.get("GITHUB_SHA", "").strip()
    if commit:
        if not COMMIT.match(commit):
            raise ScriptError("GITHUB_SHA is not a 40 character commit id")
        command.append(commit)
    result = runner(command)
    if result.returncode != 0:
        # The script writes its own error lines (for example the pin without an aarch64 wheel) to stderr.
        tail = redact("\n".join((result.stderr or "").splitlines()[-STDERR_TAIL_LINES:]))
        if tail.strip():
            emit(tail)
        raise ScriptError(f"the bundle build failed (exit {result.returncode})")
    values = _parse_output(result.stdout or "")
    key, reported, path = values["BUNDLE_KEY"], values["BUNDLE_SHA256"], Path(values["BUNDLE_FILE"])
    if not SHA256_HEX.match(reported):
        raise ScriptError("the bundle SHA-256 is malformed")
    if not key.startswith(f"{_key_prefix(registry, env)}/") or not key.endswith(".tar.gz"):
        raise ScriptError("the bundle key is outside the repository and environment prefix")
    if file_sha256(path) != reported:
        raise ScriptError("the bundle file does not match the reported SHA-256")
    emit(f"Bundle built, SHA-256 {reported}")
    return Bundle(key=key, sha256=reported, file=path)


def _checksum(sha256_hex: str) -> str:
    """The S3 checksum form of a SHA-256: base64 of the raw digest."""
    return base64.b64encode(bytes.fromhex(sha256_hex)).decode("ascii")


def _check_bucket(s3: Any, bucket: str, account: str, region: str) -> None:
    """Refuse a bucket of another account or another region before anything is uploaded."""
    try:
        head = s3.head_bucket(Bucket=bucket, ExpectedBucketOwner=account)
    except ClientError as exc:
        raise ScriptError(f"the artifacts bucket is not usable: {error_code(exc) or 'ClientError'}") from exc
    except BotoCoreError as exc:
        raise ScriptError(f"the artifacts bucket is not usable: {aws_error(exc)}") from exc
    headers = (head.get("ResponseMetadata") or {}).get("HTTPHeaders") or {}
    found = head.get("BucketRegion") or headers.get("x-amz-bucket-region")
    if found != region:
        raise ScriptError("the artifacts bucket is not in the environment region")


def _existing_checksum(s3: Any, bucket: str, key: str, account: str) -> str:
    try:
        head = s3.head_object(Bucket=bucket, Key=key, ChecksumMode="ENABLED", ExpectedBucketOwner=account)
    except ClientError as exc:
        raise ScriptError(f"cannot read the existing bundle: {error_code(exc) or 'ClientError'}") from exc
    except BotoCoreError as exc:
        raise ScriptError(f"cannot read the existing bundle: {aws_error(exc)}") from exc
    return str(head.get("ChecksumSHA256") or "")


def upload(
    bundle: Bundle,
    *,
    bucket: str,
    region: str,
    account: str,
    factory: ClientFactory,
    emit: Emit,
) -> bool:
    """Upload the bundle unless the same key already holds the same content; True when it was uploaded."""
    s3 = factory("s3", region)
    _check_bucket(s3, bucket, account, region)
    expected = _checksum(bundle.sha256)
    try:
        with bundle.file.open("rb") as body:
            s3.put_object(
                Bucket=bucket,
                Key=bundle.key,
                Body=body,
                ContentType="application/gzip",
                ChecksumSHA256=expected,
                ExpectedBucketOwner=account,
                IfNoneMatch="*",
            )
    except ClientError as exc:
        if error_code(exc) not in PRECONDITION_FAILED:
            raise ScriptError(f"cannot upload the bundle: {error_code(exc) or 'ClientError'}") from exc
    except (BotoCoreError, OSError) as exc:
        raise ScriptError(f"cannot upload the bundle: {type(exc).__name__}") from exc
    else:
        emit("Bundle uploaded")
        return True
    existing = _existing_checksum(s3, bucket, bundle.key, account)
    if not existing:
        raise ScriptError("an object with the bundle key exists and has no SHA-256 checksum to compare")
    if existing != expected:
        raise ScriptError("an object with the bundle key exists with a different SHA-256: the key is never overwritten")
    emit("Bundle already in the bucket with the same SHA-256")
    return False


def publish(
    env: str,
    *,
    environ: Mapping[str, str],
    factory: ClientFactory,
    runner: Runner,
    masker: Masker,
    emit: Emit,
    aws_root: Path = AWS_ROOT,
) -> Bundle:
    """Build the bundle of one environment and put it in the artifacts bucket."""
    bundle = build(env, environ=environ, runner=runner, emit=emit, aws_root=aws_root)
    registry = read_registry(aws_root)
    region = str(environment_entry(registry, env)["region"])
    bucket = read_bucket(factory, masker, str(registry.get("artifactsBucketParameter", "")), region)
    try:
        account = str(factory("sts", region).get_caller_identity()["Account"])
    except ClientError as exc:
        raise ScriptError(f"cannot read the caller account: {error_code(exc) or 'ClientError'}") from exc
    except (BotoCoreError, KeyError) as exc:
        raise ScriptError(f"cannot read the caller account: {type(exc).__name__}") from exc
    masker.mask(account, always=True)
    upload(bundle, bucket=bucket, region=region, account=account, factory=factory, emit=emit)
    return bundle


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: Runner = default_runner,
    factory: ClientFactory | None = None,
    aws_root: Path = AWS_ROOT,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "publish"):
        commands.add_parser(name).add_argument("--env", required=True, help="dev or prod")
    args = parser.parse_args(argv)
    source = os.environ if environ is None else environ
    try:
        if args.command == "build":
            build(args.env, environ=source, runner=runner, emit=print_line, aws_root=aws_root)
        else:
            masker = Masker(print_line)
            publish(
                args.env,
                environ=source,
                factory=factory or make_client_factory(),
                runner=runner,
                masker=masker,
                emit=print_line,
                aws_root=aws_root,
            )
    except ScriptError as exc:
        print(f"bundle refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        # Safety net: no traceback, and no message or arguments, can reach the job log.
        print(f"bundle failed: unexpected {type(exc).__name__} in the bundle step", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
