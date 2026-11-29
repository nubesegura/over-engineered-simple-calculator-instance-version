"""Cognito token verifier (task 6.1): local RSA keys, stubbed key set, no network."""

import base64
import http.client
import json
import logging
import threading
import time
import urllib.request
from collections.abc import Mapping
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from calculator_aws.adapters.outbound.cognito_token_verifier import (
    FETCH_TIMEOUT_SECONDS,
    MAX_KEY_SET_BYTES,
    CognitoTokenVerifier,
    fetch_key_set,
)
from calculator_core.domain.errors import AuthenticationError, ConfigurationError

POOL_ID = "us-east-2_AbCdEf123"
REGION = "us-east-2"
ISSUER = f"https://cognito-idp.{REGION}.amazonaws.com/{POOL_ID}"
EXPECTED_URL = f"{ISSUER}/.well-known/jwks.json"
MIN_INTERVAL = 30.0


class Signer:
    """A locally generated RSA key pair that can sign tokens and publish its public key."""

    def __init__(self, kid: str) -> None:
        self.kid = kid
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def jwk(self) -> dict[str, Any]:
        public = json.loads(RSAAlgorithm.to_jwk(self.private_key.public_key()))
        return {**public, "kid": self.kid, "alg": "RS256", "use": "sig"}

    def token(self, claims: Mapping[str, Any] | None = None, kid: str | None = None) -> str:
        payload = {
            "iss": ISSUER,
            "sub": "user-1",
            "email": "person@example.invalid",
            "token_use": "id",
            "exp": int(time.time()) + 300,
            **(claims or {}),
        }
        headers = {"kid": kid or self.kid}
        return jwt.encode(payload, self.private_key, algorithm="RS256", headers=headers)


class StubKeySet:
    """Key set fetcher that records its calls and can be told to fail."""

    def __init__(self, *signers: Signer) -> None:
        self.signers = list(signers)
        self.urls: list[str] = []
        self.error: Exception | None = None
        self.document: Any = None

    def __call__(self, url: str) -> Any:
        self.urls.append(url)
        if self.error is not None:
            raise self.error
        if self.document is not None:
            return self.document
        return {"keys": [signer.jwk() for signer in self.signers]}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def signer() -> Signer:
    return Signer("key-1")


@pytest.fixture
def clock() -> Clock:
    return Clock()


def build(keys: StubKeySet, clock: Clock) -> CognitoTokenVerifier:
    return CognitoTokenVerifier(
        POOL_ID, REGION, fetch_key_set=keys, clock=clock, min_refresh_interval=MIN_INTERVAL
    )


def test_valid_token_is_accepted_and_claims_returned(signer: Signer, clock: Clock) -> None:
    keys = StubKeySet(signer)
    claims = build(keys, clock).verify(signer.token())
    assert claims["sub"] == "user-1"
    assert claims["token_use"] == "id"
    assert keys.urls == [EXPECTED_URL]


def test_key_set_is_cached_between_calls(signer: Signer, clock: Clock) -> None:
    keys = StubKeySet(signer)
    verifier = build(keys, clock)
    verifier.verify(signer.token())
    verifier.verify(signer.token())
    assert len(keys.urls) == 1


def test_wrong_signature_is_rejected(signer: Signer, clock: Clock) -> None:
    other = Signer("key-1")
    with pytest.raises(AuthenticationError):
        build(StubKeySet(signer), clock).verify(other.token())


def test_other_issuer_is_rejected(signer: Signer, clock: Clock) -> None:
    token = signer.token({"iss": f"https://cognito-idp.{REGION}.amazonaws.com/{REGION}_Other"})
    with pytest.raises(AuthenticationError):
        build(StubKeySet(signer), clock).verify(token)


def test_expired_token_is_rejected(signer: Signer, clock: Clock) -> None:
    with pytest.raises(AuthenticationError):
        build(StubKeySet(signer), clock).verify(signer.token({"exp": int(time.time()) - 10}))


def test_token_without_expiry_is_rejected(signer: Signer, clock: Clock) -> None:
    payload = {"iss": ISSUER, "sub": "user-1"}
    token = jwt.encode(payload, signer.private_key, algorithm="RS256", headers={"kid": "key-1"})
    with pytest.raises(AuthenticationError):
        build(StubKeySet(signer), clock).verify(token)


def _unsigned_token(header: dict[str, Any], payload: dict[str, Any]) -> str:
    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return f"{part(header)}.{part(payload)}."


def test_algorithm_none_is_rejected(signer: Signer, clock: Clock) -> None:
    token = _unsigned_token(
        {"alg": "none", "kid": "key-1"}, {"iss": ISSUER, "exp": int(time.time()) + 300}
    )
    keys = StubKeySet(signer)
    with pytest.raises(AuthenticationError):
        build(keys, clock).verify(token)
    assert keys.urls == []


def test_symmetric_algorithm_is_rejected(signer: Signer, clock: Clock) -> None:
    token = jwt.encode(
        {"iss": ISSUER, "exp": int(time.time()) + 300},
        "k" * 64,
        algorithm="HS256",
        headers={"kid": "key-1"},
    )
    with pytest.raises(AuthenticationError):
        build(StubKeySet(signer), clock).verify(token)


@pytest.mark.parametrize("token", ["", "not-a-token", "a.b.c", "a.b"])
def test_malformed_token_is_rejected_without_fetching(token: str, clock: Clock) -> None:
    keys = StubKeySet()
    with pytest.raises(AuthenticationError):
        build(keys, clock).verify(token)
    assert keys.urls == []


def test_token_without_key_id_is_rejected(signer: Signer, clock: Clock) -> None:
    token = jwt.encode(
        {"iss": ISSUER, "exp": int(time.time()) + 300}, signer.private_key, algorithm="RS256"
    )
    with pytest.raises(AuthenticationError):
        build(StubKeySet(signer), clock).verify(token)


def test_rotation_is_accepted_after_one_refresh(signer: Signer, clock: Clock) -> None:
    keys = StubKeySet(signer)
    verifier = build(keys, clock)
    verifier.verify(signer.token())
    new_signer = Signer("key-2")
    keys.signers = [new_signer]
    clock.now += MIN_INTERVAL + 1
    assert verifier.verify(new_signer.token())["sub"] == "user-1"
    assert len(keys.urls) == 2


def test_unknown_key_id_triggers_exactly_one_refresh(signer: Signer, clock: Clock) -> None:
    keys = StubKeySet(signer)
    verifier = build(keys, clock)
    verifier.verify(signer.token())
    clock.now += MIN_INTERVAL + 1
    stranger = Signer("key-9")
    with pytest.raises(AuthenticationError):
        verifier.verify(stranger.token())
    assert len(keys.urls) == 2


def test_refresh_is_rate_limited(signer: Signer, clock: Clock) -> None:
    keys = StubKeySet(signer)
    verifier = build(keys, clock)
    verifier.verify(signer.token())
    stranger = Signer("key-9")
    for _ in range(5):
        with pytest.raises(AuthenticationError):
            verifier.verify(stranger.token())
    assert len(keys.urls) == 1
    clock.now += MIN_INTERVAL
    with pytest.raises(AuthenticationError):
        verifier.verify(stranger.token())
    assert len(keys.urls) == 2


def test_known_key_still_works_when_refresh_fails(signer: Signer, clock: Clock) -> None:
    keys = StubKeySet(signer)
    verifier = build(keys, clock)
    verifier.verify(signer.token())
    keys.error = OSError("unreachable")
    clock.now += MIN_INTERVAL + 1
    with pytest.raises(AuthenticationError):
        verifier.verify(Signer("key-9").token())
    assert verifier.verify(signer.token())["sub"] == "user-1"


def test_fetch_failure_with_empty_cache_rejects(signer: Signer, clock: Clock) -> None:
    keys = StubKeySet(signer)
    keys.error = OSError("unreachable")
    verifier = build(keys, clock)
    with pytest.raises(AuthenticationError):
        verifier.verify(signer.token())
    keys.error = None
    clock.now += MIN_INTERVAL + 1
    assert verifier.verify(signer.token())["sub"] == "user-1"


def test_slow_refresh_does_not_block_verification_of_cached_key(
    signer: Signer, clock: Clock
) -> None:
    started = threading.Event()
    release = threading.Event()
    stub = StubKeySet(signer)

    def slow_fetch(url: str) -> Any:
        if len(stub.urls) >= 1:
            started.set()
            release.wait(timeout=10)
        return stub(url)

    verifier = CognitoTokenVerifier(
        POOL_ID, REGION, fetch_key_set=slow_fetch, clock=clock, min_refresh_interval=MIN_INTERVAL
    )
    verifier.verify(signer.token())
    clock.now += MIN_INTERVAL + 1
    outcome: list[str] = []

    def reject_stranger() -> None:
        with pytest.raises(AuthenticationError):
            verifier.verify(Signer("key-9").token())

    def verify_cached() -> None:
        outcome.append(str(verifier.verify(signer.token())["sub"]))

    refresher = threading.Thread(target=reject_stranger)
    cached = threading.Thread(target=verify_cached)
    try:
        refresher.start()
        assert started.wait(timeout=5)
        cached.start()
        cached.join(timeout=5)
        assert not cached.is_alive()
    finally:
        release.set()
        refresher.join(timeout=5)
    assert outcome == ["user-1"]


@pytest.mark.parametrize(
    "document",
    [[], {"keys": "x"}, {"keys": []}, {"keys": [{"kid": "key-1", "kty": "oct", "k": "AAAA"}]}],
)
def test_unusable_key_set_rejects(document: Any, signer: Signer, clock: Clock) -> None:
    keys = StubKeySet(signer)
    keys.document = document
    with pytest.raises(AuthenticationError):
        build(keys, clock).verify(signer.token())


def test_malformed_keys_are_skipped_and_good_keys_kept(signer: Signer, clock: Clock) -> None:
    keys = StubKeySet(signer)
    keys.document = {"keys": ["junk", {"kid": "bad", "kty": "RSA"}, signer.jwk()]}
    assert build(keys, clock).verify(signer.token())["sub"] == "user-1"


def test_token_and_claims_are_never_logged(
    signer: Signer, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    token = signer.token()
    verifier = build(StubKeySet(signer), clock)
    verifier.verify(token)
    with pytest.raises(AuthenticationError):
        verifier.verify(token[:-4] + "AAAA")
    assert token not in caplog.text
    assert "person@example.invalid" not in caplog.text


def test_rejection_message_is_fixed(signer: Signer, clock: Clock) -> None:
    token = signer.token({"iss": "https://evil.example/pool"})
    with pytest.raises(AuthenticationError) as excinfo:
        build(StubKeySet(signer), clock).verify(token)
    assert "evil" not in str(excinfo.value)


@pytest.mark.parametrize("pool_id", ["", "nopool", "us-east-2_", "us-east-2_a/b", "_abc"])
def test_invalid_pool_id_fails_at_construction(pool_id: str) -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        CognitoTokenVerifier(pool_id, REGION)
    assert pool_id not in str(excinfo.value) or pool_id == ""


@pytest.mark.parametrize("region", ["", "US EAST", "us-east-2.evil.example/"])
def test_invalid_region_fails_at_construction(region: str) -> None:
    with pytest.raises(ConfigurationError):
        CognitoTokenVerifier(POOL_ID, region)


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, size: int) -> bytes:
        return self._body[:size]


def test_default_fetcher_reads_json_with_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_urlopen(url: str, timeout: float) -> FakeResponse:
        seen.update(url=url, timeout=timeout)
        return FakeResponse(b'{"keys": []}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert fetch_key_set(EXPECTED_URL) == {"keys": []}
    assert seen == {"url": EXPECTED_URL, "timeout": FETCH_TIMEOUT_SECONDS}


def test_default_fetcher_rejects_plain_http() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        fetch_key_set("http://example.invalid/jwks.json")


def test_default_fetcher_rejects_oversized_body(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b" " * (MAX_KEY_SET_BYTES + 1)
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: FakeResponse(body))
    with pytest.raises(ValueError, match="too large"):
        fetch_key_set(EXPECTED_URL)


class TruncatedResponse(FakeResponse):
    def read(self, size: int) -> bytes:
        raise http.client.IncompleteRead(b"{", 100)


def test_default_fetcher_reports_truncated_response_as_oserror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: TruncatedResponse(b""))
    with pytest.raises(OSError, match="key set"):
        fetch_key_set(EXPECTED_URL)


def test_truncated_key_set_response_rejects_with_authentication_error(
    signer: Signer, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: TruncatedResponse(b""))
    verifier = CognitoTokenVerifier(
        POOL_ID, REGION, fetch_key_set=fetch_key_set, clock=clock, min_refresh_interval=MIN_INTERVAL
    )
    with pytest.raises(AuthenticationError):
        verifier.verify(signer.token())
