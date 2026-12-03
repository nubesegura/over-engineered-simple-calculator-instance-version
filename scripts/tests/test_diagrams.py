"""Every diagram builder must reproduce its committed output byte for byte (``--check``).

Run from the repository root: pytest scripts/tests
The workflows page builder needs PyYAML (scripts/requirements-dev.txt): without it the builder
exits non-zero and the test fails, so a missing dependency never hides a stale page.
docs/architecture-scenarios.html has no versioned builder yet, so it is not checked here.
"""

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIAGRAMS = REPO / "scripts" / "diagrams"

BUILDERS = {
    "workflows page": DIAGRAMS / "workflows" / "build.py",
    "layers drawio": DIAGRAMS / "architect_layers.py",
    "components drawio": DIAGRAMS / "architect_components.py",
}


@pytest.mark.parametrize("builder", BUILDERS.values(), ids=BUILDERS.keys())
def test_committed_output_is_up_to_date(builder: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(builder), "--check"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, (
        f"stale output: run python {builder.relative_to(REPO)} and commit the result.\n"
        f"{result.stdout}{result.stderr}"
    )


@pytest.mark.parametrize("builder", BUILDERS.values(), ids=BUILDERS.keys())
def test_unknown_flag_is_rejected(builder: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(builder), "--no-such-flag"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 2, result.stdout + result.stderr


def test_every_builder_is_listed() -> None:
    found = set(DIAGRAMS.glob("*/build.py")) | set(DIAGRAMS.glob("architect_*.py"))
    assert found == set(BUILDERS.values())
