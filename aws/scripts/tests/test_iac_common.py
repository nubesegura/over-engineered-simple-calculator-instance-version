"""Shared helpers: runner limits, error labels, registry access, redaction."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

import iac_common
from fakes import client_error
from iac_common import ScriptError


def test_the_runner_passes_stdin_and_captures_output() -> None:
    result = iac_common.default_runner(["python3", "-c", "import sys; print(sys.stdin.read().upper())"], stdin="abc")
    assert result.returncode == 0
    assert result.stdout.strip() == "ABC"


def test_a_missing_binary_and_a_timeout_name_the_tool_only(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ScriptError, match="no-such-tool-fake could not be run"):
        iac_common.default_runner(["/secret/path/no-such-tool-fake", "--bucket", "bucket-fake-value"])

    def timeout(*args: Any, **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired("sam", 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ScriptError, match="^sam timed out$"):
        iac_common.default_runner(["/x/sam", "package", "--s3-bucket", "bucket-fake-value"])


def test_aws_error_gives_the_code_or_the_class_never_the_message() -> None:
    assert iac_common.aws_error(client_error("AccessDenied", "arn:aws:iam::123456789012:role/x")) == "AccessDenied"
    assert iac_common.aws_error(client_error("")) == "ClientError"
    from botocore.exceptions import EndpointConnectionError

    assert (
        iac_common.aws_error(EndpointConnectionError(endpoint_url="https://secret.example"))
        == "EndpointConnectionError"
    )


def test_json_files_must_be_objects(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text("[]", encoding="utf-8")
    (tmp_path / "b.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(ScriptError, match="not a JSON object"):
        iac_common.read_json_object(tmp_path / "a.json", "thing")
    with pytest.raises(ScriptError, match=r"cannot read thing \(b.json\): JSONDecodeError"):
        iac_common.read_json_object(tmp_path / "b.json", "thing")
    (tmp_path / "c.json").write_text(json.dumps({"a": 1}), encoding="utf-8")
    assert iac_common.read_json_object(tmp_path / "c.json", "thing") == {"a": 1}


def test_the_registry_names_both_roots_and_the_samconfig_sections() -> None:
    registry = iac_common.read_registry()
    entry = iac_common.environment_entry(registry, "dev")
    assert iac_common.root_stack_name(entry, "foundation") == "stk-useast2-oecalc-instance-foundation-dev"
    assert iac_common.root_stack_name(entry, "app") == "stk-useast2-oecalc-instance-app-dev"
    assert [iac_common.sam_config_env("prod", root) for root in iac_common.ROOTS] == ["prod", "prod-app"]
    with pytest.raises(ScriptError, match="not in the stack registry"):
        iac_common.root_stack_name(entry, "edge")
    with pytest.raises(ScriptError, match="staging"):
        iac_common.environment_entry(registry, "staging")


def test_a_template_with_short_tags_loads_and_a_broken_one_is_a_named_error(tmp_path: Path) -> None:
    good = tmp_path / "t.yaml"
    good.write_text(
        "Resources:\n  A:\n    Properties:\n      V: !Sub '${X}'\n      W: !GetAtt [A, B]\n", encoding="utf-8"
    )
    assert iac_common.load_template(good)["Resources"]["A"]["Properties"]["V"] == "${X}"
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [unclosed\n", encoding="utf-8")
    with pytest.raises(ScriptError, match="cannot read the template bad.yaml"):
        iac_common.load_template(bad)
    scalar = tmp_path / "s.yaml"
    scalar.write_text("just text\n", encoding="utf-8")
    with pytest.raises(ScriptError, match="not a mapping"):
        iac_common.load_template(scalar)


def test_append_lines_writes_only_when_a_path_is_given(tmp_path: Path) -> None:
    iac_common.append_lines(None, ["x"])
    target = tmp_path / "summary.md"
    iac_common.append_lines(str(target), ["a", "b"])
    iac_common.append_lines(str(target), ["c"])
    assert target.read_text(encoding="utf-8") == "a\nb\nc\n"


def test_redact_hides_arns_s3_urls_account_ids_and_given_values() -> None:
    text = "x arn:aws:s3:::b 123456789012 s3://bkt/key https://bkt.s3.us-east-2.amazonaws.com/k secret-value"
    cleaned = iac_common.redact(text, ("secret-value", ""))
    assert cleaned == "x *** ************ *** *** ***"


def test_the_client_factory_gives_a_long_read_timeout_to_lambda_only() -> None:
    factory = iac_common.make_client_factory()
    assert factory("lambda", "us-east-2").meta.config.read_timeout == iac_common.LAMBDA_READ_TIMEOUT_SECONDS
    assert factory("sts", "us-east-2").meta.config.read_timeout == 60
    assert iac_common.print_line.__name__ == "print_line"
