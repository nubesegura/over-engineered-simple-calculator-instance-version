"""Sign of life of the history worker, shared through a heartbeat file on tmpfs.

The worker touches the file every loop turn (`FileHeartbeat`); the API health check reads its
modification time (`FileWorkerLiveness`, the `WorkerLiveness` port). The file carries no
data, so a reader never parses anything.
"""

import math
import os
import time
from collections.abc import Callable
from pathlib import Path


class FileHeartbeat:
    def __init__(self, path: str) -> None:
        self._path = Path(path)

    def beat(self) -> None:
        """Create the file or refresh its modification time. Raises `OSError` on failure."""
        self._path.touch(exist_ok=True)


class FileWorkerLiveness:
    def __init__(self, path: str, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock

    def seconds_since_last_sign(self) -> float:
        """Seconds since the last beat; `math.inf` when the file is missing or unreadable."""
        try:
            modified = os.stat(self._path).st_mtime
        except (OSError, ValueError):
            return math.inf
        return max(0.0, self._clock() - modified)
