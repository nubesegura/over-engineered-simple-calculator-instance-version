#!/usr/bin/env python3
"""Offline build of the root templates: `sam build` of the foundation and the app root of one environment.

The build runs before any AWS credential exists. For each root it checks the registry against the files
(root template, every nested template, the code folder of every SAM function) and then runs `sam build`
into `$RUNNER_TEMP/oecalc-instance-<env>/<root>/build`. `cfn_package` uploads that output.

Usage (repository root):

    python aws/scripts/cfn_build.py --env dev [--root foundation|app]

Exit codes: 0 done; 1 refused or failed (the message names the cause, never a value).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from iac_common import (
    AWS_ROOT,
    ROOTS,
    Emit,
    Runner,
    ScriptError,
    default_runner,
    environment_entry,
    print_line,
    read_registry,
    redact,
    require_environment,
    sam_config_env,
    work_dir,
)

STDERR_TAIL_LINES = 50
_CODE_URI = re.compile(r"^\s*CodeUri:\s*(\S+)\s*$", re.MULTILINE)


def build_dir(environ: Mapping[str, str], env: str, root: str) -> Path:
    """Where `sam build` writes the output of one root."""
    return work_dir(environ, env, root) / "build"


def check_sources(registry: Mapping[str, Any], root: str, aws_root: Path) -> None:
    """Every template and every SAM code folder named by the registry exists."""
    cloudformation = aws_root / "cloudformation"
    spec = (registry.get("roots") or {}).get(root)
    if not isinstance(spec, dict) or not spec.get("template"):
        raise ScriptError(f"root '{root}' is not in the stack registry")
    if not (cloudformation / str(spec["template"])).is_file():
        raise ScriptError(f"the root template of {root} is missing")
    for nested in spec.get("nestedStacks", []):
        template = cloudformation / str(nested["template"])
        if not template.is_file():
            raise ScriptError(f"the template of {nested['logicalId']} is missing")
        if nested.get("sam"):
            folders = _CODE_URI.findall(template.read_text(encoding="utf-8"))
            if not folders or any(not (template.parent / folder).is_dir() for folder in folders):
                raise ScriptError(f"the code folder of {nested['logicalId']} is missing")


def build_root(
    env: str,
    root: str,
    *,
    environ: Mapping[str, str],
    runner: Runner,
    emit: Emit,
    aws_root: Path = AWS_ROOT,
) -> Path:
    """Check the sources and run `sam build` for one root; returns the build folder."""
    registry = read_registry(aws_root)
    environment_entry(registry, env)
    check_sources(registry, root, aws_root)
    cloudformation = aws_root / "cloudformation"
    target = build_dir(environ, env, root)
    result = runner(
        [
            "sam",
            "build",
            "--template-file",
            str(cloudformation / str(registry["roots"][root]["template"])),
            "--build-dir",
            str(target),
            "--config-file",
            str(cloudformation / "samconfig.toml"),
            "--config-env",
            sam_config_env(env, root),
        ]
    )
    if result.returncode != 0:
        tail = redact("\n".join((result.stderr or "").splitlines()[-STDERR_TAIL_LINES:]))
        if tail.strip():
            emit(tail)
        raise ScriptError(f"sam build of {root} failed (exit {result.returncode})")
    if not (target / "template.yaml").is_file():
        raise ScriptError(f"sam build of {root} wrote no template")
    emit(f"Build ready for {env}/{root}")
    return target


def build(
    env: str,
    *,
    roots: Sequence[str] = ROOTS,
    environ: Mapping[str, str],
    runner: Runner,
    emit: Emit,
    aws_root: Path = AWS_ROOT,
) -> list[Path]:
    """Build the given roots of one environment, foundation first."""
    require_environment(env)
    return [build_root(env, root, environ=environ, runner=runner, emit=emit, aws_root=aws_root) for root in roots]


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: Runner = default_runner,
    aws_root: Path = AWS_ROOT,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--env", required=True, help="dev or prod")
    parser.add_argument("--root", choices=ROOTS, help="build one root only (default: both)")
    args = parser.parse_args(argv)
    try:
        build(
            args.env,
            roots=(args.root,) if args.root else ROOTS,
            environ=os.environ if environ is None else environ,
            runner=runner,
            emit=print_line,
            aws_root=aws_root,
        )
    except ScriptError as exc:
        print(f"build refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        # Safety net: no traceback, and no message or arguments, can reach the job log.
        print(f"build failed: unexpected {type(exc).__name__} in the build step", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
