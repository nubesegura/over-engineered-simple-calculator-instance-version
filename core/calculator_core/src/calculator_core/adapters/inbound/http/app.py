"""FastAPI application: the HTTP inbound adapter.

Routes, body handling, the error format, CORS, the bearer token check and the error
notification live here; business rules live in the use cases. Every request gets a request
id that is returned in error bodies and passed to the use cases as the correlation id.
"""

import logging
import traceback
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from calculator_core.adapters.inbound.http.requests import (
    UNAUTHORIZED_MESSAGE,
    bearer_token,
    parse_operands,
    read_body,
)
from calculator_core.application.ports.inbound import ListHistoryQuery, PerformCalculationCommand
from calculator_core.application.ports.outbound import (
    MAX_SIGN_OF_LIFE_AGE_SECONDS,
    ErrorNotifier,
    TokenVerifier,
    WorkerLiveness,
)
from calculator_core.application.use_cases.list_history import ListHistory
from calculator_core.application.use_cases.perform_calculation import PerformCalculation
from calculator_core.domain.errors import AuthenticationError, InvalidInputError
from calculator_core.domain.events import InternalErrorOccurred
from calculator_core.domain.operand import format_decimal
from calculator_core.domain.operation import Operation

logger = logging.getLogger(__name__)

PREFIXES = ("/api/instance/v1", "/api/v1")
HEALTH_PATH = "/api/instance/v1/health"  # not offered on the neutral prefix (A2)
MAX_LOGGED_CHARS = 2000
ALLOW_METHODS = "GET,POST,OPTIONS"
ALLOW_HEADERS = "Content-Type,Authorization"
INTERNAL_ERROR_MESSAGE = "An internal error occurred."
REQUIRED_TOKEN_USE = "id"  # noqa: S105 - a Cognito claim value, not a password
_NAMED_ESCAPES = {"\r": "\\r", "\n": "\\n", "\t": "\\t"}
_HTTP_ERRORS = {
    404: ("NOT_FOUND", "Not found."),
    405: ("METHOD_NOT_ALLOWED", "Method not allowed."),
}


@dataclass(frozen=True)
class HttpDependencies:
    """What the adapter needs; the composition root fills it in from settings and adapters."""

    perform_calculation: PerformCalculation
    list_history: ListHistory
    error_notifier: ErrorNotifier
    token_verifier: TokenVerifier
    worker_liveness: WorkerLiveness
    service_name: str
    environment: str
    backend_name: str
    allowed_origin: str
    cognito_app_client_id: str
    allow_anonymous: bool  # local runs only: no token means no check


def create_app(deps: HttpDependencies) -> FastAPI:
    app = FastAPI(
        title="Calculator API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    api = _Api(deps)
    for prefix in PREFIXES:
        for operation in Operation:
            path = f"{prefix}/{operation.value}"
            app.add_api_route(path, api.calculation(operation), methods=["POST"])
            app.add_api_route(path, api.preflight, methods=["OPTIONS"])
        app.add_api_route(f"{prefix}/history", api.history, methods=["GET"])
        app.add_api_route(f"{prefix}/history", api.preflight, methods=["OPTIONS"])
    app.add_api_route(HEALTH_PATH, api.health, methods=["GET"])
    app.add_exception_handler(StarletteHTTPException, api.http_exception)  # type: ignore[arg-type]
    app.middleware("http")(api.middleware)
    return app


class _Api:
    def __init__(self, deps: HttpDependencies) -> None:
        self._deps = deps

    # --- Routes -----------------------------------------------------------------------

    def calculation(self, operation: Operation) -> Callable[[Request], Awaitable[JSONResponse]]:
        async def endpoint(request: Request) -> JSONResponse:
            await self._authenticate(request)
            raw = await read_body(request)
            _log_received(request, raw.decode("utf-8", errors="replace"))
            a, b = parse_operands(raw)
            command = PerformCalculationCommand(operation, a, b, _request_id(request))
            calculation = await run_in_threadpool(self._deps.perform_calculation.execute, command)
            return JSONResponse(
                {
                    "calculation_id": str(calculation.id),
                    "operation": calculation.operation.value,
                    "a": format_decimal(calculation.operand_a),
                    "b": format_decimal(calculation.operand_b),
                    "result": format_decimal(calculation.result),
                    "backend": self._deps.backend_name,
                }
            )

        return endpoint

    async def history(self, request: Request) -> JSONResponse:
        await self._authenticate(request)
        _log_received(request, None)
        query = ListHistoryQuery.from_params(
            request.query_params.get("limit"), request.query_params.get("cursor") or None
        )
        page = await run_in_threadpool(self._deps.list_history.execute, query)
        return JSONResponse(
            {
                "items": [vars(item) for item in page.items],
                "next_cursor": page.next_cursor,
            }
        )

    async def health(self, request: Request) -> JSONResponse:
        """No token and no call to the table or the bus: only the worker sign of life."""
        age = await run_in_threadpool(self._deps.worker_liveness.seconds_since_last_sign)
        if age > MAX_SIGN_OF_LIFE_AGE_SECONDS:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    async def preflight(self, request: Request) -> Response:
        return Response(
            status_code=200,
            headers={
                "Access-Control-Allow-Methods": ALLOW_METHODS,
                "Access-Control-Allow-Headers": ALLOW_HEADERS,
            },
        )

    # --- Authentication ---------------------------------------------------------------

    async def _authenticate(self, request: Request) -> None:
        header = request.headers.get("authorization")
        if header is None:
            if self._deps.allow_anonymous:
                return
            raise AuthenticationError(UNAUTHORIZED_MESSAGE)
        claims = await run_in_threadpool(self._deps.token_verifier.verify, bearer_token(header))
        expected = self._deps.cognito_app_client_id
        if (
            claims.get("token_use") != REQUIRED_TOKEN_USE
            or not expected
            or claims.get("aud") != expected
        ):
            raise AuthenticationError(UNAUTHORIZED_MESSAGE)

    # --- Errors, CORS and logging -----------------------------------------------------

    async def middleware(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = str(uuid.uuid4())
        try:
            response = await call_next(request)
        except AuthenticationError as error:
            logger.info("Request unauthorized: %s", error.code, extra=_ids(request))
            response = self._error(request, 401, error.code, UNAUTHORIZED_MESSAGE)
        except InvalidInputError as error:
            logger.warning(
                "Request rejected",
                extra={**_ids(request), "code": error.code, "reason": str(error)},
            )
            response = self._error(request, 400, error.code, str(error))
        except Exception as error:
            await self._internal_error(request, error)
            response = self._error(request, 500, "INTERNAL_ERROR", INTERNAL_ERROR_MESSAGE)
        response.headers["Access-Control-Allow-Origin"] = self._deps.allowed_origin
        _log_sent(request, response.status_code)
        return response

    async def http_exception(self, request: Request, exc: StarletteHTTPException) -> Response:
        code, message = _HTTP_ERRORS.get(
            exc.status_code, ("REQUEST_ERROR", "The request could not be processed.")
        )
        return self._error(request, exc.status_code, code, message)

    def _error(self, request: Request, status: int, code: str, message: str) -> JSONResponse:
        body = {"error": {"code": code, "message": message, "request_id": _request_id(request)}}
        return JSONResponse(body, status_code=status)

    async def _internal_error(self, request: Request, error: Exception) -> None:
        logger.error(
            "Internal error while processing request",
            extra={
                **_ids(request),
                "error_type": type(error).__name__,
                "frames": _frames(error),
            },
        )
        event = InternalErrorOccurred.from_exception(
            service=self._deps.service_name,
            environment=self._deps.environment,
            error=error,
            correlation_id=_request_id(request),
        )
        try:
            await run_in_threadpool(self._deps.error_notifier.notify, event)
        except Exception as notifier_error:
            logger.error(
                "ERROR_NOTIFIER_FAILED",
                extra={**_ids(request), "error_type": type(notifier_error).__name__},
            )


def _request_id(request: Request) -> str:
    request_id: str = request.state.request_id
    return request_id


def _ids(request: Request) -> dict[str, Any]:
    return {"request_id": _request_id(request)}


def _log_received(request: Request, body: str | None) -> None:
    fields: dict[str, Any] = {
        **_ids(request),
        "method": request.method,
        "path": request.url.path,
    }
    if body is not None:
        fields["body"] = _printable(body)
    if request.url.query:
        fields["query"] = _printable(request.url.query)
    logger.info("Request received", extra=fields)


def _log_sent(request: Request, status: int) -> None:
    # The routed path, not `request.url`: that one is rebuilt with the client's Host header.
    # The formatter redacts and then shortens it; the slice only bounds the redaction work.
    fields = {
        **_ids(request),
        "method": request.method,
        "path": request.scope["path"][:MAX_LOGGED_CHARS],
        "status": status,
    }
    logger.info("Response sent", extra=fields)


def _printable(text: str) -> str:
    """Cut a received value and escape control characters so it cannot forge log lines."""
    if len(text) > MAX_LOGGED_CHARS:
        text = text[:MAX_LOGGED_CHARS] + "...(truncated)"
    return "".join(_escape(char) for char in text)


def _escape(char: str) -> str:
    if char in _NAMED_ESCAPES:
        return _NAMED_ESCAPES[char]
    return char if char.isprintable() else f"\\x{ord(char):02x}"


def _frames(error: BaseException) -> list[str]:
    """Where the error happened, without the exception text (it may echo request data)."""
    return [
        f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
        for frame in traceback.extract_tb(error.__traceback__)
    ]
