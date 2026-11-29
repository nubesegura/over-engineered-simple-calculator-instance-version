"""Heartbeat file: writer and reader of the sign of life (Requirements 6.4, A13)."""

import math
import os
from pathlib import Path

from calculator_aws.adapters.outbound.file_liveness import FileHeartbeat, FileWorkerLiveness


def test_missing_file_means_no_sign_of_life(tmp_path: Path) -> None:
    assert FileWorkerLiveness(str(tmp_path / "heartbeat")).seconds_since_last_sign() == math.inf


def test_unreadable_path_never_raises(tmp_path: Path) -> None:
    assert FileWorkerLiveness(str(tmp_path / "a\0b")).seconds_since_last_sign() == math.inf


def test_beat_creates_the_file_and_refreshes_it(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    FileHeartbeat(str(path)).beat()
    os.utime(path, (1000, 1000))

    liveness = FileWorkerLiveness(str(path), clock=lambda: 1030.0)
    assert liveness.seconds_since_last_sign() == 30.0

    FileHeartbeat(str(path)).beat()
    assert FileWorkerLiveness(str(path)).seconds_since_last_sign() < 5.0


def test_age_is_never_negative(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat"
    FileHeartbeat(str(path)).beat()
    os.utime(path, (2000, 2000))

    assert FileWorkerLiveness(str(path), clock=lambda: 1000.0).seconds_since_last_sign() == 0.0
