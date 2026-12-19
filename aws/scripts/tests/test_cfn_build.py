"""Offline build: sources checked against the registry, one sam build per root."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import cfn_build
from fakes import FakeRunner, Output, completed
from iac_common import ScriptError


@pytest.fixture
def environ(tmp_path: Path) -> dict[str, str]:
    return {"RUNNER_TEMP": str(tmp_path / "runner")}


def runner_writing_templates() -> FakeRunner:
    runner = FakeRunner()

    def action(command: list[str]) -> None:
        target = Path(command[command.index("--build-dir") + 1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "template.yaml").write_text("Resources: {}\n", encoding="utf-8")

    runner.actions.append(action)
    return runner


def test_both_roots_are_built_foundation_first(aws_tree: Path, environ: dict[str, str]) -> None:
    runner = runner_writing_templates()
    out = Output()
    folders = cfn_build.build("dev", environ=environ, runner=runner, emit=out, aws_root=aws_tree)
    assert [c[c.index("--config-env") + 1] for c in runner.commands] == ["dev", "dev-app"]
    assert [c[c.index("--template-file") + 1].rsplit("/", 1)[1] for c in runner.commands] == [
        "root-foundation.yaml",
        "root-app.yaml",
    ]
    assert all((folder / "template.yaml").is_file() for folder in folders)
    assert out.lines == ["Build ready for dev/foundation", "Build ready for dev/app"]


def test_one_root_can_be_built_alone(aws_tree: Path, environ: dict[str, str]) -> None:
    runner = runner_writing_templates()
    cfn_build.build("prod", roots=("app",), environ=environ, runner=runner, emit=Output(), aws_root=aws_tree)
    assert [c[c.index("--config-env") + 1] for c in runner.commands] == ["prod-app"]


def test_a_failing_build_shows_the_redacted_tail_and_fails(aws_tree: Path, environ: dict[str, str]) -> None:
    runner = FakeRunner()
    runner.results = [completed(1, stderr="boom in arn:aws:s3:::secret-bucket and 123456789012")]
    out = Output()
    with pytest.raises(ScriptError, match=r"sam build of foundation failed \(exit 1\)"):
        cfn_build.build("dev", environ=environ, runner=runner, emit=out, aws_root=aws_tree)
    assert "secret-bucket" not in out.text
    assert "123456789012" not in out.text


def test_a_build_without_output_fails(aws_tree: Path, environ: dict[str, str]) -> None:
    with pytest.raises(ScriptError, match="wrote no template"):
        cfn_build.build("dev", environ=environ, runner=FakeRunner(), emit=Output(), aws_root=aws_tree)


def test_a_missing_nested_template_is_found_before_sam_runs(aws_tree: Path, environ: dict[str, str]) -> None:
    (aws_tree / "cloudformation" / "templates" / "nested" / "network.yaml").unlink()
    runner = FakeRunner()
    with pytest.raises(ScriptError, match="NetworkStack"):
        cfn_build.build("dev", environ=environ, runner=runner, emit=Output(), aws_root=aws_tree)
    assert runner.commands == []


def test_a_missing_function_code_folder_is_found_before_sam_runs(aws_tree: Path, environ: dict[str, str]) -> None:
    shutil.rmtree(aws_tree / "src" / "natswitch")
    runner = FakeRunner()
    with pytest.raises(ScriptError, match="code folder of NetworkStack"):
        cfn_build.build("dev", environ=environ, runner=runner, emit=Output(), aws_root=aws_tree)
    assert runner.commands == []


def test_runner_temp_is_required(aws_tree: Path) -> None:
    with pytest.raises(ScriptError, match="RUNNER_TEMP"):
        cfn_build.build("dev", environ={}, runner=FakeRunner(), emit=Output(), aws_root=aws_tree)


def test_an_unknown_environment_is_refused(aws_tree: Path, environ: dict[str, str]) -> None:
    with pytest.raises(ScriptError, match="staging"):
        cfn_build.build("staging", environ=environ, runner=FakeRunner(), emit=Output(), aws_root=aws_tree)


def test_main_returns_one_on_a_refusal_and_never_a_traceback(
    aws_tree: Path, environ: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    code = cfn_build.main(["--env", "dev"], environ=environ, runner=FakeRunner(), aws_root=aws_tree)
    assert code == 1
    assert "build refused" in capsys.readouterr().err


def test_main_hides_an_unexpected_error(
    aws_tree: Path, environ: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(command: list[str], *, stdin: str | None = None) -> None:
        raise RuntimeError("secret detail 123456789012")

    code = cfn_build.main(["--env", "dev"], environ=environ, runner=broken, aws_root=aws_tree)  # type: ignore[arg-type]
    err = capsys.readouterr().err
    assert code == 1
    assert "RuntimeError" in err
    assert "123456789012" not in err
