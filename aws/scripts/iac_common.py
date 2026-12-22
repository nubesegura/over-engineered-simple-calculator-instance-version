"""Helpers shared by the CloudFormation deploy scripts.

Nothing here reads credentials or prints a value: clients, the command runner and the output
function are injected by the callers, so the scripts run against fakes in tests.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, time
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import boto3
import yaml
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

AWS_ROOT = Path(__file__).resolve().parents[1]
CLOUDFORMATION_ROOT = AWS_ROOT / "cloudformation"
TEMPLATES_DIR = CLOUDFORMATION_ROOT / "templates"
STACKS_FILE = TEMPLATES_DIR / "stacks.json"
ENVIRONMENTS = ("dev", "prod")
ROOTS = ("foundation", "app")
NAT_TIME_ZONE = "America/Panama"
NAT_WINDOW = (time(21, 50), time(22, 10))  # start included, end excluded

# (service name, region) -> client. Tests pass a factory that returns fakes.
ClientFactory = Callable[[str, str], Any]
# Writes one line of output. Tests collect the lines.
Emit = Callable[[str], None]
Sleep = Callable[[float], None]


class Runner(Protocol):
    """Runs one command and returns its result; `stdin` is fed to the process (never put in the arguments)."""

    def __call__(self, command: list[str], *, stdin: str | None = None) -> subprocess.CompletedProcess[str]: ...


RUNNER_TIMEOUT_SECONDS = 1800
LAMBDA_READ_TIMEOUT_SECONDS = 900  # the NAT scheduler waits for the gateway inside one invocation
_ACCOUNT_ID = re.compile(r"\b\d{12}\b")
_ARN = re.compile(r"arn:aws[a-z-]*:\S*")
_S3_URI = re.compile(r"s3://\S*")
_S3_HTTPS_URL = re.compile(r"https?://(?:[\w.-]+\.)?s3[\w.-]*\.amazonaws\.com(?:\.cn)?\S*")


class ScriptError(Exception):
    """A script refused or failed; the message names the cause and never holds a value."""


def default_runner(command: list[str], *, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell, capturing its output, with a bounded time.

    A timeout or a missing binary becomes a ScriptError that names the tool only: the argument
    list can hold a bucket name and is never echoed.
    """
    tool = Path(command[0]).name if command else "command"
    try:
        return subprocess.run(  # noqa: S603
            command,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=RUNNER_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise ScriptError(f"{tool} timed out") from exc
    except OSError as exc:
        raise ScriptError(f"{tool} could not be run ({type(exc).__name__})") from exc


def make_client_factory(profile: str | None = None) -> ClientFactory:
    """Real boto3 clients with bounded timeouts and standard retries."""
    session = boto3.Session(profile_name=profile)

    def factory(service: str, region: str) -> Any:
        read_timeout = LAMBDA_READ_TIMEOUT_SECONDS if service == "lambda" else 60
        config = Config(
            retries={"mode": "standard", "max_attempts": 5},
            connect_timeout=5,
            read_timeout=read_timeout,
        )
        return session.client(service, region_name=region, config=config)

    return factory


def error_code(exc: ClientError) -> str:
    """The AWS error code of a ClientError, or an empty string."""
    return str(exc.response.get("Error", {}).get("Code", ""))


def aws_error(exc: ClientError | BotoCoreError) -> str:
    """The error code of a ClientError or the class name of another botocore error; never the message."""
    if isinstance(exc, ClientError):
        return error_code(exc) or "ClientError"
    return type(exc).__name__


def read_json_object(path: Path, what: str) -> dict[str, Any]:
    """A JSON file that must hold an object; the error names the file, not its content."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ScriptError(f"cannot read {what} ({path.name}): {type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise ScriptError(f"{what} ({path.name}) is not a JSON object")
    return data


def in_night_window(moment: datetime) -> bool:
    """True when the moment falls in the dev window around the nightly NAT switch-off."""
    return NAT_WINDOW[0] <= moment.astimezone(ZoneInfo(NAT_TIME_ZONE)).time() < NAT_WINDOW[1]


def require_environment(env: str) -> None:
    """Fail with a named error for an environment that is not dev or prod."""
    if env not in ENVIRONMENTS:
        raise ScriptError(f"unknown environment '{env}' (expected one of {', '.join(ENVIRONMENTS)})")


def read_registry(aws_root: Path = AWS_ROOT) -> dict[str, Any]:
    """The stack registry (stacks.json)."""
    return read_json_object(aws_root / "cloudformation" / "templates" / "stacks.json", "stack registry")


def environment_entry(registry: Mapping[str, Any], env: str) -> dict[str, Any]:
    """The registry entry of one environment (region, parameter file, root stack names)."""
    require_environment(env)
    entry = (registry.get("environments") or {}).get(env)
    if not isinstance(entry, dict) or not entry.get("region") or not entry.get("parameters"):
        raise ScriptError(f"environment '{env}' is not in the stack registry")
    return entry


def root_stack_name(entry: Mapping[str, Any], root: str) -> str:
    """The name of the root stack of `root` (foundation or app) in an environment entry."""
    name = (entry.get("rootStacks") or {}).get(root)
    if root not in ROOTS or not name:
        raise ScriptError(f"root stack '{root}' is not in the stack registry")
    return str(name)


def sam_config_env(env: str, root: str) -> str:
    """The samconfig.toml section of a root: `<env>` for the foundation, `<env>-app` for the app."""
    return env if root == "foundation" else f"{env}-app"


def work_dir(environ: Mapping[str, str], env: str, root: str) -> Path:
    """Scratch folder of one root (sam build output and packaged template) under RUNNER_TEMP."""
    runner_temp = environ.get("RUNNER_TEMP", "").strip()
    if not runner_temp:
        raise ScriptError("RUNNER_TEMP is empty")
    return Path(runner_temp) / f"oecalc-instance-{env}" / root


class _TemplateLoader(yaml.SafeLoader):
    """Safe YAML loader that accepts the short intrinsic tags (`!Ref`, `!Sub`, ...) of a template."""


def _ignore_tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)  # type: ignore[arg-type]


_TemplateLoader.add_multi_constructor("!", _ignore_tag)


def load_template(path: Path) -> dict[str, Any]:
    """A CloudFormation template as plain data (intrinsic tags are read as their operand)."""
    try:
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=_TemplateLoader)  # noqa: S506
    except (OSError, yaml.YAMLError) as exc:
        raise ScriptError(f"cannot read the template {path.name}: {type(exc).__name__}") from exc
    if not isinstance(document, dict):
        raise ScriptError(f"the template {path.name} is not a mapping")
    return document


def append_lines(path: str | None, lines: Sequence[str]) -> None:
    """Append lines to a workflow file (job summary) when the runner provides it."""
    if path:
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.writelines(f"{line}\n" for line in lines)


def print_line(line: str) -> None:
    """Print one line at once: a mask command must reach the runner before any line it hides."""
    print(line, flush=True)


def redact(text: str, hidden: tuple[str, ...] = ()) -> str:
    """Hide the given values, ARNs, S3 URLs and any 12-digit number in text that comes from another tool."""
    for value in hidden:
        if value:
            text = text.replace(value, "***")
    for pattern in (_ARN, _S3_URI, _S3_HTTPS_URL):
        text = pattern.sub("***", text)
    return _ACCOUNT_ID.sub("************", text)
