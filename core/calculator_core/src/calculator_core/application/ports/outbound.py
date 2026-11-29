"""Outbound ports: what the use cases need from the outside world.

They are `typing.Protocol` interfaces: the docstring states the contract and each adapter
implements it for a concrete technology.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Protocol
from uuid import UUID

from calculator_core.application.cursor import HistoryCursor
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.events import CalculationPerformed, InternalErrorOccurred


class RecordOutcome(Enum):
    STORED = "stored"
    DUPLICATE = "duplicate"


@dataclass(frozen=True)
class HistoryPage:
    """At most `limit` items, newest first; `has_more` tells whether older ones exist."""

    items: list[Calculation]
    has_more: bool


class EventPublisher(Protocol):
    def publish(self, event: CalculationPerformed) -> None:
        """Publish the event.

        Must raise `InfrastructureError` if the event was not published.
        """


class CalculationRepository(Protocol):
    def save(self, calculation: Calculation) -> RecordOutcome:
        """Persist the calculation with a conditional write on its id.

        Returns `STORED`, or `DUPLICATE` when that id was already recorded (the existing
        record is left untouched). Must raise `InfrastructureError` on any storage failure.
        """

    def list_recent(self, limit: int, after: HistoryCursor | None) -> HistoryPage:
        """Return up to `limit` calculations, newest first, ties by id descending.

        With `after`, only calculations strictly older than that position (by occurrence
        time, then id) are returned. `after` is already validated. Must raise
        `InfrastructureError` on any storage failure.
        """


class ErrorNotifier(Protocol):
    def notify(self, event: InternalErrorOccurred) -> None:
        """Notify an internal error.

        May raise; the caller logs the failure and never lets it break the request flow.
        """


class Clock(Protocol):
    def now(self) -> datetime:
        """Current date and time, timezone-aware (UTC)."""


class IdGenerator(Protocol):
    def new_id(self) -> UUID:
        """New unique identifier."""


class TokenVerifier(Protocol):
    def verify(self, token: str) -> Mapping[str, Any]:
        """Verify the bearer token and return its claims.

        Must raise `AuthenticationError` when the token is not valid for any reason,
        including when the keys needed to check it cannot be obtained (fail closed). The
        caller checks `token_use` and `aud` itself.
        """


MAX_SIGN_OF_LIFE_AGE_SECONDS = 120.0


class WorkerLiveness(Protocol):
    def seconds_since_last_sign(self) -> float:
        """Seconds since the history worker of this instance last showed it is running.

        The sign of life measures that the worker loop runs, not that AWS calls succeed.
        Returns `math.inf` when there is no sign at all (the worker never ran). Never
        raises. The health check reports unhealthy above `MAX_SIGN_OF_LIFE_AGE_SECONDS`.
        """
