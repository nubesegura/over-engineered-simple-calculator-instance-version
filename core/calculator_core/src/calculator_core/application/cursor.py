"""The history cursor: the position after the last item of a page.

On the wire it is opaque text (base64 of a JSON object). Decoding accepts only exactly the
expected key names and types, so a tampered or foreign cursor never reaches a repository
(threat model F2).
"""

import base64
import binascii
import json
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from calculator_core.application.errors import InvalidQueryError

# A real cursor is about 100 characters; the cap keeps hostile input from reaching the parser.
MAX_CURSOR_LENGTH = 512
_KEYS = frozenset({"t", "id"})


@dataclass(frozen=True)
class HistoryCursor:
    occurred_at: datetime
    calculation_id: UUID


def encode_cursor(position: HistoryCursor) -> str:
    payload = json.dumps(
        {"t": position.occurred_at.isoformat(), "id": str(position.calculation_id)}
    )
    return base64.urlsafe_b64encode(payload.encode()).decode()


def decode_cursor(cursor: str) -> HistoryCursor:
    """Raise `InvalidQueryError` unless the cursor was produced by `encode_cursor`."""
    if len(cursor) > MAX_CURSOR_LENGTH:
        raise _invalid()
    try:
        payload = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(payload, dict) or payload.keys() != _KEYS:
            raise _invalid()
        timestamp, identifier = payload["t"], payload["id"]
        if not isinstance(timestamp, str) or not isinstance(identifier, str):
            raise _invalid()
        occurred_at = datetime.fromisoformat(timestamp)
        calculation_id = UUID(identifier)
    except (ValueError, binascii.Error) as error:
        raise _invalid() from error
    # Only the canonical forms written by `encode_cursor` are accepted, and a time without
    # an offset would be ambiguous.
    if (
        occurred_at.tzinfo is None
        or occurred_at.isoformat() != timestamp
        or str(calculation_id) != identifier
    ):
        raise _invalid()
    return HistoryCursor(occurred_at=occurred_at, calculation_id=calculation_id)


def _invalid() -> InvalidQueryError:
    return InvalidQueryError("Invalid cursor.")
