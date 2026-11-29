"""Offline checks of the instance assets (tasks 12.2 and 12.3); standard library only.

Usage: python aws/scripts/check_instance_assets.py [--schema agent-schema.json]

Checks, from the repository root (found from this file):
- both CloudWatch agent files are JSON, collect exactly the API, worker and system log files with the
  group names of the design, never the key directory, flush within 30 s; the dev file has no `traces`
  key and the prod file listens for OTLP on 127.0.0.1 only;
- with `--schema` (the agent's JSON schema, draft 4) and the `jsonschema` package, both files validate;
- the two units run as the service user, restart on failure, are hardened, read the environment file;
  the worker may stop for at least 90 s; the API unit never gives up restarting;
- no shell tracing (xtrace) in `aws/instance` and `aws/scripts`; the bootstrap never prints the key and
  silences `openssl`;
- every variable of the table of `aws_root.py` is written to the environment file by the bootstrap.
"""

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INSTANCE = REPO / "aws" / "instance"
LOG_FILES = ["/var/log/calc/api.log", "/var/log/calc/worker.log", "/var/log/calc/system.log"]
OPTIONAL_VARIABLES = {"BACKEND_NAME", "LOG_LEVEL"}  # have defaults in the application


def check_agent(env: str, schema: Path | None) -> list[str]:
    problems: list[str] = []
    path = INSTANCE / "cloudwatch-agent" / f"agent-{env}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data["logs"]["logs_collected"]["files"]["collect_list"]
    paths = [entry["file_path"] for entry in entries]
    if sorted(paths) != sorted(LOG_FILES) or len(paths) != len(set(paths)):
        problems.append(f"{path.name}: collected files are {paths}, expected exactly {LOG_FILES}")
    for entry in entries:
        kind = Path(entry["file_path"]).stem
        expected_group = f"lg-useast2-oecalc-instance-{kind}-{env}"
        if entry.get("log_group_name") != expected_group:
            problems.append(
                f"{path.name}: {entry['file_path']} goes to {entry.get('log_group_name')}, expected {expected_group}"
            )
    if any(entry["file_path"].startswith("/run") for entry in entries):
        problems.append(f"{path.name}: the key directory must never be collected")
    if int(data["logs"].get("force_flush_interval", 5)) > 30:
        problems.append(f"{path.name}: force_flush_interval must keep delivery under one minute (30 s or less)")
    if env == "dev" and "traces" in data:
        problems.append(f"{path.name}: the dev file must not have a traces key")
    if env == "prod":
        otlp = data.get("traces", {}).get("traces_collected", {}).get("otlp", {})
        endpoints = [otlp.get("grpc_endpoint", ""), otlp.get("http_endpoint", "")]
        if not all(endpoint.startswith("127.0.0.1:") for endpoint in endpoints):
            problems.append(f"{path.name}: the OTLP listeners must be on 127.0.0.1 (grpc and http)")
    if schema is not None:
        try:
            import jsonschema  # type: ignore[import-untyped,import-not-found,unused-ignore]
        except ImportError:
            problems.append("--schema given but the jsonschema package is not installed")
        else:
            try:
                jsonschema.Draft4Validator(json.loads(schema.read_text(encoding="utf-8"))).validate(data)
            except jsonschema.ValidationError as error:
                problems.append(f"{path.name}: does not validate against the agent schema: {error.message}")
    return problems


def unit_settings(path: Path) -> dict[str, list[str]]:
    settings: dict[str, list[str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(("#", "[")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        settings.setdefault(key.strip(), []).append(value.strip())
    return settings


def check_units() -> list[str]:
    problems: list[str] = []
    required = {
        "User": "calc",
        "Restart": "on-failure",
        "NoNewPrivileges": "yes",
        "PrivateTmp": "yes",
        "ProtectSystem": "strict",
        "EnvironmentFile": "/etc/calc/calc.env",
    }
    for name in ("calc-api.service", "calc-worker.service"):
        settings = unit_settings(INSTANCE / "systemd" / name)
        for key, value in required.items():
            if settings.get(key, [None])[0] != value:
                problems.append(f"{name}: {key} must be {value}")
    worker = unit_settings(INSTANCE / "systemd" / "calc-worker.service")
    stop = worker.get("TimeoutStopSec", ["0"])[0]
    if not stop.isdigit() or int(stop) < 90:
        problems.append("calc-worker.service: TimeoutStopSec must be at least 90 seconds")
    if unit_settings(INSTANCE / "systemd" / "calc-api.service").get("StartLimitIntervalSec", [""])[0] != "0":
        problems.append(
            "calc-api.service: StartLimitIntervalSec must be 0 so a failing start-up keeps failing (criterion 4.5)"
        )
    return problems


def check_scripts() -> list[str]:
    problems: list[str] = []
    for folder in (INSTANCE, REPO / "aws" / "scripts"):
        for path in sorted(folder.rglob("*.sh")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                code = line.split("#", 1)[0]
                if re.search(r"\bset\s+-[a-z]*x|\bxtrace\b|bash\s+-x", code):
                    problems.append(f"{path.relative_to(REPO)}:{number}: shell tracing is not allowed")
    bootstrap = (INSTANCE / "bootstrap.sh").read_text(encoding="utf-8")
    for number, line in enumerate(bootstrap.splitlines(), start=1):
        code = line.split("#", 1)[0]
        if re.search(r"\b(cat|echo|printf|tee|less|head|tail)\b.*server\.key", code):
            problems.append(f"bootstrap.sh:{number}: the key must never be printed")
    if not re.search(r"openssl req .*\\\n.*> */dev/null 2>&1", bootstrap):
        problems.append("bootstrap.sh: the openssl command must redirect its output to /dev/null")
    return problems


def check_environment_names() -> list[str]:
    source = (REPO / "aws" / "src" / "calculator_aws" / "config" / "aws_root.py").read_text(encoding="utf-8")
    table = source.split('"""', 2)[1]
    names = set(re.findall(r"^\| ([A-Z][A-Z0-9_]+) \|", table, flags=re.MULTILINE))
    bootstrap = (INSTANCE / "bootstrap.sh").read_text(encoding="utf-8")
    written = set(re.findall(r"^\s*put ([A-Z][A-Z0-9_]+) ", bootstrap, flags=re.MULTILINE))
    missing = sorted(names - written - OPTIONAL_VARIABLES)
    return [f"bootstrap.sh does not write {', '.join(missing)} (listed in aws_root.py)"] if missing else []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--schema", type=Path, default=None, help="CloudWatch agent JSON schema (draft 4)")
    args = parser.parse_args()
    problems = check_agent("dev", args.schema) + check_agent("prod", args.schema)
    problems += check_units() + check_scripts() + check_environment_names()
    for problem in problems:
        print(f"FAIL {problem}")
    if not problems:
        print("instance assets: all checks passed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
