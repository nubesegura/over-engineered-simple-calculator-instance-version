"""Test doubles for the ports. They live in tests/, not in production code."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from calculator_core.application.cursor import HistoryCursor
from calculator_core.application.ports.outbound import HistoryPage, RecordOutcome
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.errors import AuthenticationError, InfrastructureError
from calculator_core.domain.events import CalculationPerformed, InternalErrorOccurred

FIXED_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
APP_CLIENT_ID = "test-app-client-id"
FIXED_ID = UUID("12345678-1234-5678-1234-567812345678")


class FixedClock:
    def now(self) -> datetime:
        return FIXED_NOW


class FixedIdGenerator:
    def new_id(self) -> UUID:
        return FIXED_ID


class FailingPublisher:
    def publish(self, event: CalculationPerformed) -> None:
        raise InfrastructureError("The bus is down")


class FailingRepository:
    def save(self, calculation: Calculation) -> RecordOutcome:
        raise InfrastructureError("The table is down")

    def list_recent(self, limit: int, after: HistoryCursor | None) -> HistoryPage:
        raise InfrastructureError("The table is down")


class CrashingPublisher:
    """An unexpected bug: not a CalculatorError, with text that must never leak."""

    def publish(self, event: CalculationPerformed) -> None:
        raise RuntimeError("secret detail 123.456 Bearer abc")


class FailingNotifier:
    def __init__(self) -> None:
        self.calls = 0

    def notify(self, event: InternalErrorOccurred) -> None:
        self.calls += 1
        raise RuntimeError("notifier down, secret text")


def valid_claims(**overrides: str) -> dict[str, str]:
    """Claims of an ID token issued for the test app client."""
    return {"token_use": "id", "aud": APP_CLIENT_ID, "sub": "user-claim-value", **overrides}


class FakeTokenVerifier:
    def __init__(
        self, claims: Mapping[str, Any] | None = None, error: Exception | None = None
    ) -> None:
        self.claims = valid_claims() if claims is None else claims
        self.error = error
        self.tokens: list[str] = []

    def verify(self, token: str) -> Mapping[str, Any]:
        self.tokens.append(token)
        if self.error is not None:
            raise self.error
        return self.claims


def rejecting_verifier() -> FakeTokenVerifier:
    return FakeTokenVerifier(error=AuthenticationError("Unauthorized."))


class StubLiveness:
    def __init__(self, age_seconds: float) -> None:
        self.age_seconds = age_seconds

    def seconds_since_last_sign(self) -> float:
        return self.age_seconds
