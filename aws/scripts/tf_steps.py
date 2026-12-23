#!/usr/bin/env python3
"""Application bundle of the dev Terraform path and the unit outputs that the other scripts read (spec 005).

Builds (and in mode deploy publishes) the bundle and hands its key to the compute unit. No identifier or bucket name
is printed. Exit codes: 0 done; 1 refused or failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

import bundle
from cfn_package import read_bucket
from iac_common import (
    AWS_ROOT,
    ClientFactory,
    Emit,
    ScriptError,
    append_lines,
    aws_error,
    default_runner,
    environment_entry,
    make_client_factory,
    print_line,
    read_registry,
)
from mask import Masker

ENV = "dev"


def tf_output(directory: Path, unit: str, name: str) -> str:
    """One string output of a unit, or "" when the unit has no state."""
    path = directory / f"{unit}.json"
    if not path.is_file():
        return ""
    try:
        return str(json.loads(path.read_text(encoding="utf-8")).get(name, {}).get("value") or "")
    except (ValueError, AttributeError) as exc:
        raise ScriptError(f"the outputs of the {unit} unit cannot be read") from exc


def publish_bundle(
    mode: str,
    *,
    environ: Mapping[str, str],
    factory: ClientFactory,
    emit: Emit,
    aws_root: Path = AWS_ROOT,
) -> None:
    """Build or publish the bundle and write TG_BUNDLE_KEY and TG_BUNDLE_SHA256 to GITHUB_ENV."""
    registry = read_registry(aws_root)
    masker = Masker(emit)
    if mode == "deploy":
        built = bundle.publish(
            ENV, environ=environ, factory=factory, runner=default_runner, masker=masker, emit=emit, aws_root=aws_root
        )
    else:
        built = bundle.build(ENV, environ=environ, runner=default_runner, emit=emit, aws_root=aws_root)
    if not built.key.startswith(f"{registry['repository']}/{ENV}/"):
        raise ScriptError("the bundle key belongs to another environment or repository")
    if mode == "deploy":
        region = str(environment_entry(registry, ENV)["region"])
        bucket = read_bucket(factory, masker, str(registry.get("artifactsBucketParameter", "")), region)
        try:
            factory("s3", region).head_object(Bucket=bucket, Key=built.key)
        except (ClientError, BotoCoreError) as exc:
            raise ScriptError(f"the bundle is missing in the artifacts bucket ({aws_error(exc)})") from exc
    append_lines(environ.get("GITHUB_ENV"), [f"TG_BUNDLE_KEY={built.key}", f"TG_BUNDLE_SHA256={built.sha256}"])


def main(
    argv: Sequence[str] | None = None,
    *,
    factory: ClientFactory | None = None,
    environ: Mapping[str, str] = os.environ,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--mode", required=True, choices=("deploy", "review-only"))
    args = parser.parse_args(argv)
    try:
        publish_bundle(args.mode, environ=environ, factory=factory or make_client_factory(), emit=print_line)
    except ScriptError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        # Safety net: the message and arguments of these errors can hold ARNs, account ids or bucket names.
        print(f"failed: unexpected {type(exc).__name__} in the bundle step", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
