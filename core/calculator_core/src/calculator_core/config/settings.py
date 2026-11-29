"""Settings read from environment variables.

| Variable | Meaning | Default |
|---|---|---|
| ENVIRONMENT | `local`, `dev` or `prod` | `local` |
| BACKEND_NAME | backend name shown in API answers | `instance` |
| ALLOWED_ORIGIN | CORS origin; in `prod` an `https://` origin, never `*` | `*` |
| COGNITO_USER_POOL_ID | required unless `local` | empty |
| COGNITO_APP_CLIENT_ID | required unless `local` | empty |
| LOG_LEVEL | level of the application loggers | `INFO` |

An invalid value fails at start with a `ConfigurationError` that names the variable and
never prints its value.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from calculator_core.domain.errors import ConfigurationError

LOCAL_ENVIRONMENT = "local"
ENVIRONMENTS = (LOCAL_ENVIRONMENT, "dev", "prod")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


@dataclass(frozen=True)
class Settings:
    environment: str = LOCAL_ENVIRONMENT
    backend_name: str = "instance"
    allowed_origin: str = "*"
    cognito_user_pool_id: str = ""
    cognito_app_client_id: str = ""
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if self.environment not in ENVIRONMENTS:
            raise ConfigurationError(f"ENVIRONMENT must be one of {', '.join(ENVIRONMENTS)}.")
        if self.log_level not in LOG_LEVELS:
            raise ConfigurationError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}.")
        if self.environment != LOCAL_ENVIRONMENT:
            _require("COGNITO_USER_POOL_ID", self.cognito_user_pool_id)
            _require("COGNITO_APP_CLIENT_ID", self.cognito_app_client_id)
        if self.environment == "prod" and not _is_https_origin(self.allowed_origin):
            raise ConfigurationError("ALLOWED_ORIGIN must be an https:// origin in prod.")

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        return cls(
            environment=env.get("ENVIRONMENT", cls.environment),
            backend_name=env.get("BACKEND_NAME", cls.backend_name),
            allowed_origin=env.get("ALLOWED_ORIGIN", cls.allowed_origin),
            cognito_user_pool_id=env.get("COGNITO_USER_POOL_ID", cls.cognito_user_pool_id),
            cognito_app_client_id=env.get("COGNITO_APP_CLIENT_ID", cls.cognito_app_client_id),
            log_level=env.get("LOG_LEVEL", cls.log_level).upper(),
        )


def _is_https_origin(value: str) -> bool:
    parts = urlsplit(value)
    return (
        parts.scheme == "https"
        and bool(parts.netloc)
        and not (parts.path or parts.query or parts.fragment)
    )


def _require(name: str, value: str) -> None:
    if not value.strip():
        raise ConfigurationError(f"Environment variable {name} is required.")
