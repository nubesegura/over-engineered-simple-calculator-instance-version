"""Task 3.1: history route (Requirements 2 and 5)."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from calculator_core.domain.calculation import Calculation
from calculator_core.domain.operation import Operation
from tests.adapters.conftest import AUTH, ORIGIN, PREFIXES, Harness

BASE = datetime(2026, 1, 1, 10, tzinfo=UTC)


def _seed(harness: Harness, count: int) -> list[str]:
    ids = [UUID(int=index + 1) for index in range(count)]
    for index, calculation_id in enumerate(ids):
        harness.repository.save(
            Calculation(
                id=calculation_id,
                operation=Operation.DIV,
                operand_a=Decimal("10"),
                operand_b=Decimal("0.5"),
                result=Decimal("2E+1"),
                occurred_at=BASE + timedelta(minutes=index),
                correlation_id="corr",
            )
        )
    return [str(calculation_id) for calculation_id in reversed(ids)]


def _get(harness: Harness, prefix: str, **params: str):  # type: ignore[no-untyped-def]
    return harness.client.get(f"{prefix}/history", params=params, headers=AUTH)


@pytest.mark.parametrize("prefix", PREFIXES)
def test_empty_history(harness: Harness, prefix: str) -> None:
    response = _get(harness, prefix)

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert response.json() == {"items": [], "next_cursor": None}


@pytest.mark.parametrize("prefix", PREFIXES)
def test_items_have_exactly_six_fields_and_no_backend(harness: Harness, prefix: str) -> None:
    _seed(harness, 1)

    (item,) = _get(harness, prefix).json()["items"]

    assert item == {
        "calculation_id": str(UUID(int=1)),
        "operation": "div",
        "a": "10",
        "b": "0.5",
        "result": "20",
        "occurred_at": "2026-01-01T10:00:00+00:00",
    }


def test_default_limit_cap_and_paging_with_the_cursor(harness: Harness) -> None:
    newest_first = _seed(harness, 125)

    first = _get(harness, "/api/v1").json()
    capped = _get(harness, "/api/v1", limit="1000").json()
    assert len(first["items"]) == 20
    assert len(capped["items"]) == 100

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(4):
        params = {"limit": "50", **({"cursor": cursor} if cursor else {})}
        page = _get(harness, "/api/instance/v1", **params).json()
        seen += [item["calculation_id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == newest_first
    assert cursor is None


def test_an_empty_cursor_means_the_first_page(harness: Harness) -> None:
    _seed(harness, 2)

    assert len(_get(harness, "/api/v1", cursor="").json()["items"]) == 2


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"limit": "abc"}, "limit must be an integer."),
        ({"limit": "1.5"}, "limit must be an integer."),
        ({"limit": ""}, "limit must be an integer."),
        ({"limit": "0"}, "limit must be greater than 0."),
        ({"limit": "-1"}, "limit must be greater than 0."),
        ({"cursor": "tampered"}, "Invalid cursor."),
        ({"cursor": "A" * 5000}, "Invalid cursor."),
    ],
)
@pytest.mark.parametrize("prefix", PREFIXES)
def test_invalid_query_is_a_400_without_notification(
    harness: Harness, prefix: str, params: dict[str, str], message: str
) -> None:
    response = _get(harness, prefix, **params)

    assert response.status_code == 400
    assert response.headers["access-control-allow-origin"] == ORIGIN
    error = response.json()["error"]
    assert (error["code"], error["message"]) == ("INVALID_QUERY", message)
    uuid.UUID(error["request_id"])
    assert harness.notifier.reports == []
