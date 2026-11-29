"""Criteria 2.1 to 2.6 and threat model F2: paging, limits and the opaque cursor."""

import base64
import json
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from calculator_core.adapters.outbound.in_memory.repository import InMemoryCalculationRepository
from calculator_core.application.cursor import HistoryCursor, decode_cursor, encode_cursor
from calculator_core.application.errors import InvalidQueryError
from calculator_core.application.ports.inbound import ListHistoryQuery
from calculator_core.application.use_cases.list_history import ListHistory
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.errors import InfrastructureError, InvalidInputError
from calculator_core.domain.operation import Operation
from tests.fakes import FailingRepository

BASE = datetime(2026, 1, 1, 10, tzinfo=UTC)
ID_LOW = UUID("00000000-0000-0000-0000-000000000001")
ID_HIGH = UUID("ffffffff-0000-0000-0000-000000000001")


def _calculation(calculation_id: UUID, occurred_at: datetime) -> Calculation:
    return Calculation(
        id=calculation_id,
        operation=Operation.DIV,
        operand_a=Decimal("10"),
        operand_b=Decimal("0.5"),
        result=Decimal("2E+1"),
        occurred_at=occurred_at,
        correlation_id="corr",
    )


def _seed(count: int) -> tuple[InMemoryCalculationRepository, list[str]]:
    """`count` calculations, one minute apart; returns the ids newest first."""
    repository = InMemoryCalculationRepository()
    ids = [UUID(int=index + 1) for index in range(count)]
    for index, calculation_id in enumerate(ids):
        repository.save(_calculation(calculation_id, BASE + timedelta(minutes=index)))
    return repository, [str(calculation_id) for calculation_id in reversed(ids)]


def _list(
    repository: InMemoryCalculationRepository, limit: str | None = None, cursor: str | None = None
) -> Any:
    return ListHistory(repository).execute(ListHistoryQuery.from_params(limit, cursor))


def test_empty_history() -> None:
    page = _list(InMemoryCalculationRepository())

    assert (page.items, page.next_cursor) == ([], None)


def test_items_expose_exactly_six_fields_and_no_backend() -> None:
    repository = InMemoryCalculationRepository()
    repository.save(_calculation(ID_LOW, BASE))

    item = _list(repository).items[0]

    assert vars(item) == {
        "calculation_id": str(ID_LOW),
        "operation": "div",
        "a": "10",
        "b": "0.5",
        "result": "20",
        "occurred_at": "2026-01-01T10:00:00+00:00",
    }


def test_order_is_time_descending_then_id_descending() -> None:
    repository = InMemoryCalculationRepository()
    repository.save(_calculation(ID_HIGH, BASE))
    repository.save(_calculation(ID_LOW, BASE))
    repository.save(_calculation(UUID(int=5), BASE + timedelta(seconds=1)))

    ids = [item.calculation_id for item in _list(repository).items]

    assert ids == [str(UUID(int=5)), str(ID_HIGH), str(ID_LOW)]


def test_default_limit_is_20_and_next_cursor_is_set() -> None:
    repository, newest_first = _seed(25)

    page = _list(repository)

    assert [item.calculation_id for item in page.items] == newest_first[:20]
    assert page.next_cursor is not None


def test_limit_above_100_is_capped() -> None:
    repository, _ = _seed(120)

    assert len(_list(repository, limit="1000").items) == 100


def test_limit_that_fits_everything_has_no_next_cursor() -> None:
    repository, _ = _seed(3)

    assert _list(repository, limit="3").next_cursor is None


def test_paging_over_three_pages_with_the_cursor() -> None:
    repository, newest_first = _seed(5)

    first = _list(repository, limit="2")
    second = _list(repository, limit="2", cursor=first.next_cursor)
    third = _list(repository, limit="2", cursor=second.next_cursor)

    pages = [first, second, third]
    assert [[item.calculation_id for item in page.items] for page in pages] == [
        newest_first[0:2],
        newest_first[2:4],
        newest_first[4:5],
    ]
    assert third.next_cursor is None


def test_paging_never_skips_or_repeats_items_with_equal_times() -> None:
    repository = InMemoryCalculationRepository()
    ids = [UUID(int=index + 1) for index in range(5)]
    for calculation_id in ids:
        repository.save(_calculation(calculation_id, BASE))

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(5):
        page = _list(repository, limit="2", cursor=cursor)
        seen += [item.calculation_id for item in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break

    assert seen == [str(calculation_id) for calculation_id in reversed(ids)]


@pytest.mark.parametrize(
    ("limit", "message"),
    [
        ("abc", "limit must be an integer."),
        ("1.5", "limit must be an integer."),
        ("", "limit must be an integer."),
        ("9" * 5000, "limit must be an integer."),
        ("0", "limit must be greater than 0."),
        ("-3", "limit must be greater than 0."),
    ],
    ids=lambda value: value[:40],
)
def test_invalid_limit_is_an_invalid_query(limit: str, message: str) -> None:
    with pytest.raises(InvalidQueryError) as error:
        _list(InMemoryCalculationRepository(), limit=limit)

    assert str(error.value) == message
    assert error.value.code == "INVALID_QUERY"
    assert isinstance(error.value, InvalidInputError)


def _raw_cursor(payload: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


VALID_PAYLOAD = {"t": "2026-01-01T10:00:00+00:00", "id": str(ID_LOW)}


@pytest.mark.parametrize(
    "cursor",
    [
        "not base64 !!",
        "abc",
        base64.urlsafe_b64encode(b"\xff\xfe not json").decode(),
        base64.urlsafe_b64encode(b"{broken").decode(),
        _raw_cursor([1, 2]),
        _raw_cursor("text"),
        _raw_cursor({"t": VALID_PAYLOAD["t"]}),
        _raw_cursor({"id": VALID_PAYLOAD["id"]}),
        _raw_cursor({**VALID_PAYLOAD, "extra": "x"}),
        _raw_cursor({"t": 1, "id": VALID_PAYLOAD["id"]}),
        _raw_cursor({"t": VALID_PAYLOAD["t"], "id": 7}),
        _raw_cursor({"t": VALID_PAYLOAD["t"], "id": None}),
        _raw_cursor({"t": "yesterday", "id": VALID_PAYLOAD["id"]}),
        _raw_cursor({"t": "2026-01-01T10:00:00", "id": VALID_PAYLOAD["id"]}),
        _raw_cursor({"t": VALID_PAYLOAD["t"], "id": "not-a-uuid"}),
        _raw_cursor({"t": VALID_PAYLOAD["t"], "id": "{" + str(ID_LOW) + "}"}),
        _raw_cursor({"t": VALID_PAYLOAD["t"], "id": ID_LOW.hex}),
        base64.urlsafe_b64encode(b"[" * 100000).decode(),
        "A" * 100000,
    ],
    ids=lambda cursor: cursor[:40],
)
def test_tampered_or_malformed_cursors_are_rejected(cursor: str) -> None:
    with pytest.raises(InvalidQueryError) as error:
        _list(InMemoryCalculationRepository(), cursor=cursor)

    assert str(error.value) == "Invalid cursor."


def test_cursor_round_trip_keeps_the_exact_position() -> None:
    position = HistoryCursor(occurred_at=BASE, calculation_id=ID_HIGH)

    assert decode_cursor(encode_cursor(position)) == position


def test_cursor_is_opaque_urlsafe_text() -> None:
    encoded = encode_cursor(HistoryCursor(occurred_at=BASE, calculation_id=ID_HIGH))

    assert encoded.isascii()
    assert str(ID_HIGH) not in encoded
    assert "+" not in encoded
    assert "/" not in encoded


def test_repository_failure_propagates() -> None:
    with pytest.raises(InfrastructureError):
        ListHistory(FailingRepository()).execute(ListHistoryQuery())


def test_a_cursor_from_a_different_zone_offset_is_accepted_and_positions_correctly() -> None:
    repository, newest_first = _seed(3)
    position = HistoryCursor(
        occurred_at=(BASE + timedelta(minutes=2)).astimezone(timezone(timedelta(hours=2))),
        calculation_id=UUID(int=3),
    )

    page = _list(repository, cursor=encode_cursor(position))

    assert [item.calculation_id for item in page.items] == newest_first[1:]
