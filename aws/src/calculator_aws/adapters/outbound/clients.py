"""Shared boto3 client settings for the request path.

A lost outbound path must answer 500 quickly instead of hanging a request, so the timeouts
are short and the retries bounded: one call takes at most
`MAX_ATTEMPTS * (CONNECT_TIMEOUT_SECONDS + READ_TIMEOUT_SECONDS)` seconds plus backoff.
"""

from typing import Any

import boto3
from botocore.config import Config

CONNECT_TIMEOUT_SECONDS = 2
READ_TIMEOUT_SECONDS = 3
MAX_ATTEMPTS = 2

REQUEST_PATH_CONFIG = Config(
    connect_timeout=CONNECT_TIMEOUT_SECONDS,
    read_timeout=READ_TIMEOUT_SECONDS,
    retries={"total_max_attempts": MAX_ATTEMPTS, "mode": "standard"},
)


# The worker long polls for 20 s, so its read timeout is longer; one turn of the loop takes at
# most `MAX_ATTEMPTS * (CONNECT_TIMEOUT_SECONDS + WORKER_READ_TIMEOUT_SECONDS)` seconds plus
# backoff, well under the 120 s sign of life limit.
WORKER_READ_TIMEOUT_SECONDS = 25

WORKER_CONFIG = Config(
    connect_timeout=CONNECT_TIMEOUT_SECONDS,
    read_timeout=WORKER_READ_TIMEOUT_SECONDS,
    retries={"total_max_attempts": MAX_ATTEMPTS, "mode": "standard"},
)


def build_client(service: str, region: str | None = None) -> Any:
    """Create a client of the service with the request path timeouts and retries."""
    return boto3.client(service, region_name=region, config=REQUEST_PATH_CONFIG)


def build_worker_client(service: str, region: str | None = None) -> Any:
    """Create a client for the worker loop (read timeout above the long poll wait)."""
    return boto3.client(service, region_name=region, config=WORKER_CONFIG)
