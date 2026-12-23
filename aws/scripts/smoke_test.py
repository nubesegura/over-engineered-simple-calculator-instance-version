#!/usr/bin/env python3
"""Smoke test of the API through the load balancer, without depending on public DNS.

    python aws/scripts/smoke_test.py --env dev|prod [--tries 20] [--interval 15]

The script reads the app root output `LoadBalancerDnsName` itself and masks it before use; nothing is handed
over through `GITHUB_OUTPUT`. The API host is the shared API host name (`API_HOST_NAME`). curl connects to the
load balancer (`--connect-to`) while SNI and Host stay the API host, so certificate validation stays on:

1. `GET /api/instance/v1/health` must answer 200.
2. `POST /api/instance/v1/add` and `POST /api/v1/add` without a token must answer 401 with the error code
   `UNAUTHORIZED`.

The checks repeat up to `--tries` times, `--interval` seconds apart (the first TLS use of a new custom name and the
registration of the instances need a moment); every curl call is limited to 10 seconds, so the run is bounded.
Only status codes and the error code are printed. Exit code 0 when all checks pass, 1 when they do not, 2 on bad input.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

from iac_common import (
    AWS_ROOT,
    ENVIRONMENTS,
    ClientFactory,
    ScriptError,
    aws_error,
    environment_entry,
    make_client_factory,
    print_line,
    read_registry,
    redact,
    require_environment,
    root_stack_name,
)
from mask import Masker
from tf_steps import tf_output

HEALTH_PATH = "/api/instance/v1/health"
PROTECTED_PATHS = ("/api/instance/v1/add", "/api/v1/add")
HOST_VARIABLE = "API_HOST_NAME"
OUTPUT_KEY = "LoadBalancerDnsName"
DEFAULT_TRIES = 20
DEFAULT_INTERVAL_SECONDS = 15
CURL_TIMEOUT_SECONDS = 10
UNAUTHORIZED_CODE = "UNAUTHORIZED"

TLS_EXIT_CODES = {35, 51, 53, 54, 58, 59, 60, 64, 66, 77, 80, 82, 83, 90, 91}
CURL_MEANINGS = {6: "domain does not resolve", 7: "connection refused", 28: "request timed out"}


@dataclass(frozen=True)
class CurlResult:
    """Outcome of one curl run."""

    returncode: int
    stdout: str
    stderr: str


Curl = Callable[[Sequence[str]], CurlResult]
Sleeper = Callable[[float], None]


class SmokeTestError(Exception):
    """Raised when the smoke test cannot pass; the message states the meaning of the failure."""


def run_curl(args: Sequence[str]) -> CurlResult:
    """Run curl without a shell and capture its output."""
    try:
        completed = subprocess.run(  # noqa: S603
            list(args), capture_output=True, text=True, check=False, timeout=CURL_TIMEOUT_SECONDS + 5
        )
    except subprocess.TimeoutExpired as exc:
        raise SmokeTestError("curl did not finish in time") from exc
    except OSError as exc:
        raise SmokeTestError(f"curl could not be run ({type(exc).__name__})") from exc
    return CurlResult(completed.returncode, completed.stdout, completed.stderr)


def validate_name(label: str, value: str | None) -> str:
    """Return a usable host name or fail at once for an empty or ``None`` value."""
    cleaned = (value or "").strip()
    if not cleaned or cleaned.lower() == "none" or any(c in cleaned for c in "/: \t"):
        raise SmokeTestError(f"{label} is empty, 'None' or not a bare host name")
    return cleaned


def build_command(host: str, target: str, method: str, path: str, extra: Sequence[str] = ()) -> list[str]:
    """The curl command: connect to the load balancer, SNI and Host = the API host, headers and body in stdout."""
    return [
        "curl",
        "--silent",
        "--show-error",
        "--max-time",
        str(CURL_TIMEOUT_SECONDS),
        "--connect-to",
        f"{host}:443:{target}:443",
        "--request",
        method,
        "--include",
        *extra,
        f"https://{host}{path}",
    ]


def parse_response(result: CurlResult) -> tuple[int, str]:
    """The HTTP status and the body, or an error with the meaning of a curl failure."""
    if result.returncode != 0:
        if result.returncode in TLS_EXIT_CODES:
            raise SmokeTestError(f"TLS error (curl exit {result.returncode}): wrong or untrusted certificate")
        meaning = CURL_MEANINGS.get(result.returncode, "curl failed")
        raise SmokeTestError(f"{meaning} (curl exit {result.returncode})")
    head, _, rest = result.stdout.replace("\r\n", "\n").partition("\n\n")
    first = head.splitlines()[0].split() if head.startswith("HTTP/") else []
    if len(first) < 2 or not first[1].isdigit():
        raise SmokeTestError("no HTTP status in the response")
    return int(first[1]), rest


def check_health(host: str, target: str, curl: Curl) -> None:
    """The health path must answer 200."""
    status, _ = parse_response(curl(build_command(host, target, "GET", HEALTH_PATH)))
    if status != 200:
        raise SmokeTestError(f"GET {HEALTH_PATH} answered {status}, expected 200")


def _error_code(body: str) -> str:
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    error = data.get("error") if isinstance(data, dict) else None
    return str(error.get("code", "")) if isinstance(error, dict) else ""


def check_unauthenticated_post(host: str, target: str, path: str, curl: Curl) -> None:
    """The POST without a token must answer 401 with the error code UNAUTHORIZED."""
    extra = ["--header", "Content-Type: application/json", "--data", '{"a":1,"b":2}']
    status, body = parse_response(curl(build_command(host, target, "POST", path, extra)))
    if status != 401:
        raise SmokeTestError(f"POST {path} answered {status}, expected 401")
    if _error_code(body) != UNAUTHORIZED_CODE:
        raise SmokeTestError(f"POST {path} answered 401 without the error code {UNAUTHORIZED_CODE}")


def run_smoke_test(
    host: str,
    target: str,
    *,
    curl: Curl = run_curl,
    sleep: Sleeper = time.sleep,
    tries: int = DEFAULT_TRIES,
    interval: float = DEFAULT_INTERVAL_SECONDS,
) -> None:
    """Run all checks up to `tries` times; raise with the last failure when none succeeds."""
    last_error = "no attempt made"
    for attempt in range(1, tries + 1):
        try:
            check_health(host, target, curl)
            for path in PROTECTED_PATHS:
                check_unauthenticated_post(host, target, path, curl)
        except SmokeTestError as error:
            last_error = str(error)
            print(f"attempt {attempt}/{tries} failed: {last_error}")
            if attempt < tries:
                sleep(interval)
        else:
            print(f"attempt {attempt}/{tries} passed: health 200, POST without a token 401 {UNAUTHORIZED_CODE}")
            return
    raise SmokeTestError(f"smoke test failed after {tries} tries: {last_error}")


def load_balancer_target(env: str, factory: ClientFactory, masker: Masker, aws_root: Path) -> str:
    """The DNS name of the load balancer from the app root outputs, masked before use."""
    entry = environment_entry(read_registry(aws_root), env)
    stack = root_stack_name(entry, "app")
    try:
        outputs = factory("cloudformation", str(entry["region"])).describe_stacks(StackName=stack)["Stacks"][0][
            "Outputs"
        ]
        value = next(str(item["OutputValue"]) for item in outputs if item["OutputKey"] == OUTPUT_KEY)
    except (ClientError, BotoCoreError) as exc:
        raise ScriptError(f"cannot read the app stack outputs: {aws_error(exc)}") from exc
    except (KeyError, IndexError, StopIteration) as exc:
        raise ScriptError(f"the app stack has no output {OUTPUT_KEY}") from exc
    masker.mask(value, always=True)
    return value


def main(
    argv: Sequence[str] | None = None,
    *,
    factory: ClientFactory | None = None,
    curl: Curl = run_curl,
    sleep: Sleeper = time.sleep,
    aws_root: Path = AWS_ROOT,
    environ: Mapping[str, str] | None = None,
) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS)
    parser.add_argument("--tries", type=int, default=DEFAULT_TRIES)
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_SECONDS)
    parser.add_argument("--tf-outputs", type=Path, help="Terraform path: folder with the unit outputs")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    if args.tries < 1 or args.interval < 0:
        print("--tries must be at least 1 and --interval not negative", file=sys.stderr)
        return 2
    variables = os.environ if environ is None else environ
    masker = Masker(print_line)
    try:
        require_environment(args.env)
        host = validate_name(HOST_VARIABLE, variables.get(HOST_VARIABLE))
        if args.tf_outputs:
            target = tf_output(args.tf_outputs, "edge", "dns_name")
            masker.mask(target, always=True)
        else:
            target = load_balancer_target(args.env, factory or make_client_factory(), masker, aws_root)
        run_smoke_test(
            host,
            validate_name("load balancer DNS name", target),
            curl=curl,
            sleep=sleep,
            tries=args.tries,
            interval=args.interval,
        )
    except (ScriptError, SmokeTestError) as error:
        print(f"FAIL: {redact(masker.scrub(str(error)))}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: unexpected {type(exc).__name__} in the smoke test", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
