"""Fixtures shared by the script tests: a writable copy of the real aws tree and fake foundation outputs."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from support import REAL_AWS


@pytest.fixture
def aws_tree(tmp_path: Path) -> Path:
    """A writable copy of aws/cloudformation and of the code folder of the NAT switch function."""
    root = tmp_path / "aws"
    shutil.copytree(REAL_AWS / "cloudformation", root / "cloudformation")
    shutil.copytree(REAL_AWS / "src" / "natswitch", root / "src" / "natswitch", ignore=shutil.ignore_patterns("tests"))
    return root
