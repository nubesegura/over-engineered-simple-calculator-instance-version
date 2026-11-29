"""Cognito ID token verifier: RS256 signature, issuer and expiry against the pool key set.

This is the only module that imports `jwt` and `cryptography`. The key set of the pool is
fetched over HTTPS, cached in the process and replaced as a whole on a refresh. A token
signed with an unknown key id triggers one refresh, and refreshes are at least
`min_refresh_interval` seconds apart, so invalid tokens cannot force a fetch per request.
With no usable key the token is rejected (fail closed). The token text and its claims are
never logged and never put in an error message; the caller checks `token_use` and `aud`.
"""

import http.client
import json
import re
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

from calculator_core.domain.errors import AuthenticationError, ConfigurationError

KeySetFetcher = Callable[[str], Any]

ALGORITHM = "RS256"
DEFAULT_MIN_REFRESH_INTERVAL_SECONDS = 60.0
FETCH_TIMEOUT_SECONDS = 3.0
MAX_KEY_SET_BYTES = 65536

_POOL_ID = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d_[0-9A-Za-z]+$")
_REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
_REJECTED = "The token is not valid."


def fetch_key_set(url: str) -> Any:
    """Fetch and decode the JSON key set. Raises `OSError` or `ValueError` on any failure."""
    if not url.startswith("https://"):
        raise ValueError("The key set URL must use HTTPS.")
    try:
        with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT_SECONDS) as response:  # noqa: S310
            body = response.read(MAX_KEY_SET_BYTES + 1)
    except http.client.HTTPException as error:
        raise OSError("The key set response was incomplete or malformed.") from error
    if len(body) > MAX_KEY_SET_BYTES:
        raise ValueError("The key set is too large.")
    return json.loads(body)


def _parse_keys(document: Any) -> dict[str, RSAPublicKey]:
    """Return the usable RSA keys by key id; entries that cannot be used are skipped."""
    entries = document.get("keys") if isinstance(document, Mapping) else None
    if not isinstance(entries, list):
        return {}
    keys: dict[str, RSAPublicKey] = {}
    for entry in entries:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("kid"), str):
            continue
        try:
            key = jwt.PyJWK(dict(entry)).key
        except jwt.PyJWTError:
            continue
        if isinstance(key, RSAPublicKey):
            keys[entry["kid"]] = key
    return keys


class CognitoTokenVerifier:
    """`TokenVerifier` for the ID tokens of one Cognito user pool."""

    def __init__(
        self,
        user_pool_id: str,
        region: str,
        *,
        fetch_key_set: KeySetFetcher = fetch_key_set,
        clock: Callable[[], float] = time.monotonic,
        min_refresh_interval: float = DEFAULT_MIN_REFRESH_INTERVAL_SECONDS,
    ) -> None:
        if not _POOL_ID.match(user_pool_id):
            raise ConfigurationError("COGNITO_USER_POOL_ID is not a valid user pool id.")
        if not _REGION.match(region):
            raise ConfigurationError("The AWS region is not valid.")
        self._issuer = f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}"
        self._key_set_url = f"{self._issuer}/.well-known/jwks.json"
        self._fetch_key_set = fetch_key_set
        self._clock = clock
        self._min_refresh_interval = min_refresh_interval
        self._keys: dict[str, RSAPublicKey] = {}
        self._last_refresh: float | None = None
        self._lock = threading.Lock()

    def verify(self, token: str) -> Mapping[str, Any]:
        key = self._key_for(self._key_id(token))
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[ALGORITHM],
                issuer=self._issuer,
                options={"require": ["exp", "iss"], "verify_aud": False},
            )
        except jwt.PyJWTError:
            raise AuthenticationError(_REJECTED) from None
        return claims

    @staticmethod
    def _key_id(token: str) -> str:
        try:
            header = jwt.get_unverified_header(token)
        except (jwt.PyJWTError, TypeError):
            raise AuthenticationError(_REJECTED) from None
        key_id = header.get("kid")
        if header.get("alg") != ALGORITHM or not isinstance(key_id, str):
            raise AuthenticationError(_REJECTED)
        return key_id

    def _key_for(self, key_id: str) -> RSAPublicKey:
        with self._lock:
            key = self._keys.get(key_id)
            if key is not None:
                return key
            if not self._may_refresh():
                raise AuthenticationError(_REJECTED)
            self._last_refresh = self._clock()
        fresh = self._download_keys()
        with self._lock:
            if fresh:
                self._keys = fresh
            key = self._keys.get(key_id)
        if key is None:
            raise AuthenticationError(_REJECTED)
        return key

    def _may_refresh(self) -> bool:
        if self._last_refresh is None:
            return True
        return self._clock() - self._last_refresh >= self._min_refresh_interval

    def _download_keys(self) -> dict[str, RSAPublicKey]:
        """Fetch the key set without holding the lock; a failed fetch yields no keys."""
        try:
            return _parse_keys(self._fetch_key_set(self._key_set_url))
        except (OSError, ValueError):
            return {}
