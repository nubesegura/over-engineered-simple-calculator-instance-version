"""Instance metadata service (IMDSv2) reads used by the worker: instance id and target state.

Every read is best effort: a failure returns `None` and never raises, so an unreachable
service cannot stop the worker loop.
"""

import urllib.request
from collections.abc import Callable

BASE_URL = "http://169.254.169.254/latest"
TIMEOUT_SECONDS = 2.0
SESSION_TTL_SECONDS = "60"
TERMINATED_STATE = "Terminated"

Fetcher = Callable[[str, str, dict[str, str]], str]


def fetch_text(method: str, url: str, headers: dict[str, str]) -> str:
    request = urllib.request.Request(url, method=method, headers=headers)  # noqa: S310
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        return str(response.read().decode("ascii")).strip()


class InstanceMetadata:
    def __init__(self, fetch: Fetcher = fetch_text, base_url: str = BASE_URL) -> None:
        self._fetch = fetch
        self._base_url = base_url

    def instance_id(self) -> str | None:
        return self._read("meta-data/instance-id")

    def target_lifecycle_state(self) -> str | None:
        """The Auto Scaling target state (`InService`, `Terminated`...); `None` if unknown."""
        return self._read("meta-data/autoscaling/target-lifecycle-state")

    def _read(self, path: str) -> str | None:
        try:
            token = self._fetch(
                "PUT",
                f"{self._base_url}/api/token",
                {"X-aws-ec2-metadata-token-ttl-seconds": SESSION_TTL_SECONDS},
            )
            return self._fetch(
                "GET", f"{self._base_url}/{path}", {"X-aws-ec2-metadata-token": token}
            )
        except (OSError, ValueError):
            return None
