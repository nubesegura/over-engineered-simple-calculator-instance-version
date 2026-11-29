"""Reading and checking what the client sent: body size, JSON shape, bearer header."""

import json
from decimal import Decimal
from typing import Any

from starlette.requests import Request

from calculator_core.domain.errors import AuthenticationError, InvalidInputError
from calculator_core.domain.operand import parse_operand

MAX_BODY_BYTES = 16 * 1024
MAX_TOKEN_LENGTH = 8192
UNAUTHORIZED_MESSAGE = "Unauthorized."


class RequestValidationError(InvalidInputError):
    """The request does not have the expected shape (size, JSON, missing fields)."""

    code = "VALIDATION_ERROR"


async def read_body(request: Request) -> bytes:
    """Read the body, refusing more than `MAX_BODY_BYTES` before buffering it all."""
    declared = request.headers.get("content-length")
    if (
        declared is not None
        and declared.isascii()
        and declared.isdigit()
        and int(declared) > MAX_BODY_BYTES
    ):
        raise _too_large()
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise _too_large()
        chunks.append(chunk)
    return b"".join(chunks)


def parse_operands(raw: bytes) -> tuple[Decimal, Decimal]:
    """Return operands `a` and `b` from a JSON object body."""
    if not raw:
        raise RequestValidationError("Request body is required.")
    try:
        # parse_float=Decimal keeps 0.1 from reaching the domain as 0.1000000000000000055...
        body = json.loads(raw.decode("utf-8"), parse_float=Decimal)
    except (ValueError, ArithmeticError, RecursionError) as error:
        raise RequestValidationError("Request body must be valid JSON.") from error
    if not isinstance(body, dict):
        raise RequestValidationError("Request body must be a JSON object.")
    return _operand(body, "a"), _operand(body, "b")


def _operand(body: dict[str, Any], name: str) -> Decimal:
    if name not in body:
        raise RequestValidationError(f"Field '{name}' is required.")
    return parse_operand(body[name], name)


def bearer_token(header: str) -> str:
    """Return the token of an `Authorization: Bearer <token>` header or raise."""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token or " " in token or len(token) > MAX_TOKEN_LENGTH:
        raise AuthenticationError(UNAUTHORIZED_MESSAGE)
    return token


def _too_large() -> RequestValidationError:
    return RequestValidationError("Request body is too large.")
