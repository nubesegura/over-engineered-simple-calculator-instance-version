from collections.abc import Mapping
from typing import Any


class LocalTokenVerifier:
    """Local stand-in: vouches for any token as an ID token of the configured app client.

    It only exists for `ENVIRONMENT=local`; the container rejects it anywhere else.
    """

    def __init__(self, app_client_id: str) -> None:
        self._app_client_id = app_client_id

    def verify(self, token: str) -> Mapping[str, Any]:
        return {"token_use": "id", "aud": self._app_client_id}
