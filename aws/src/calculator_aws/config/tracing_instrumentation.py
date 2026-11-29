"""Spans of the API process: the request, the token check, `PutEvents` and the DynamoDB reads.

Span attributes come from a fixed allow-list: method, route template, status code, operation
name and correlation id. Bodies, headers, query values and token claims are never read. No
trace context is ever written into an event or a queue message (backlog IB-06).
"""

import re
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry.context import Context
from opentelemetry.propagators.aws import AwsXRayPropagator
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from calculator_core.application.cursor import HistoryCursor
from calculator_core.application.ports.outbound import (
    CalculationRepository,
    EventPublisher,
    HistoryPage,
    RecordOutcome,
    TokenVerifier,
)
from calculator_core.domain.calculation import Calculation
from calculator_core.domain.events import CalculationPerformed

ATTR_METHOD = "http.request.method"
ATTR_ROUTE = "http.route"
ATTR_STATUS = "http.response.status_code"
ATTR_OPERATION = "operation.name"
ATTR_CORRELATION_ID = "correlation.id"
ALLOWED_ATTRIBUTES = frozenset(
    {ATTR_METHOD, ATTR_ROUTE, ATTR_STATUS, ATTR_OPERATION, ATTR_CORRELATION_ID}
)

OP_REQUEST = "http.request"
OP_TOKEN_CHECK = "token.verify"  # noqa: S105 - an operation name, not a password
OP_PUT_EVENTS = "events.PutEvents"
OP_HISTORY_READ = "dynamodb.Query"

KNOWN_METHODS = frozenset({"GET", "POST", "OPTIONS", "HEAD", "PUT", "PATCH", "DELETE"})
UNMATCHED_ROUTE = "unmatched"
TRACE_HEADER = "X-Amzn-Trace-Id"
MAX_TRACE_HEADER_CHARS = 512
# The load balancer sends `Root=` only. The propagator needs a parent id to continue the trace
# id, so a fixed placeholder stands for the load balancer, which exports no segment itself.
LOAD_BALANCER_PARENT = "0000000000000001"
_ROOT_ONLY = re.compile(r"^\s*Root=[^;=\s]+\s*;?\s*$")

_PROPAGATOR = AwsXRayPropagator()


def set_allowed(span: Span, name: str, value: str | int) -> None:
    """Set an attribute, refusing any name outside the allow-list."""
    if name not in ALLOWED_ATTRIBUTES:
        raise ValueError(f"Span attribute {name} is not in the allow-list.")
    span.set_attribute(name, value)


@contextmanager
def operation_span(tracer: Tracer, operation: str) -> Generator[Span]:
    """Child span of the current request span; failures mark it as an error without text."""
    with tracer.start_as_current_span(
        operation, record_exception=False, set_status_on_exception=False
    ) as span:
        set_allowed(span, ATTR_OPERATION, operation)
        try:
            yield span
        except BaseException:
            span.set_status(Status(StatusCode.ERROR))
            raise


class TracingMiddleware:
    """Pure ASGI middleware: one SERVER span per HTTP request, continuing the incoming trace."""

    def __init__(self, app: ASGIApp, tracer: Tracer) -> None:
        self._app = app
        self._tracer = tracer

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        method = _method(scope)
        status: list[int] = []

        async def capture(message: Message) -> None:
            if message["type"] == "http.response.start":
                status.append(int(message["status"]))
            await send(message)

        with self._tracer.start_as_current_span(
            method,
            context=_incoming_context(scope),
            kind=SpanKind.SERVER,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                await self._app(scope, receive, capture)
            finally:
                _describe_request(span, scope, method, status[0] if status else None)


def _describe_request(span: Span, scope: Scope, method: str, status: int | None) -> None:
    route = getattr(scope.get("route"), "path_format", None) or UNMATCHED_ROUTE
    span.update_name(f"{method} {route}")
    set_allowed(span, ATTR_OPERATION, OP_REQUEST)
    set_allowed(span, ATTR_METHOD, method)
    set_allowed(span, ATTR_ROUTE, route)
    correlation_id = scope.get("state", {}).get("request_id")
    if isinstance(correlation_id, str):
        set_allowed(span, ATTR_CORRELATION_ID, correlation_id)
    if status is not None:
        set_allowed(span, ATTR_STATUS, status)
    if status is None or status >= 500:
        span.set_status(Status(StatusCode.ERROR))


def _method(scope: Scope) -> str:
    method = str(scope.get("method", ""))
    return method if method in KNOWN_METHODS else "OTHER"


def _incoming_context(scope: Scope) -> Context:
    """Continue the trace id of the load balancer header; a malformed header starts a new trace."""
    values = [
        value.decode("latin-1")
        for name, value in scope.get("headers", [])
        if name.lower() == TRACE_HEADER.lower().encode("latin-1")
    ]
    if len(values) != 1 or len(values[0]) > MAX_TRACE_HEADER_CHARS:
        return Context()
    header = values[0]
    if _ROOT_ONLY.match(header):
        header = f"{header.rstrip().rstrip(';')};Parent={LOAD_BALANCER_PARENT}"
    return _PROPAGATOR.extract({TRACE_HEADER: header})


class TracedTokenVerifier:
    def __init__(self, inner: TokenVerifier, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    def verify(self, token: str) -> Mapping[str, Any]:
        with operation_span(self._tracer, OP_TOKEN_CHECK):
            return self._inner.verify(token)


class TracedEventPublisher:
    def __init__(self, inner: EventPublisher, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    def publish(self, event: CalculationPerformed) -> None:
        with operation_span(self._tracer, OP_PUT_EVENTS) as span:
            set_allowed(span, ATTR_CORRELATION_ID, event.correlation_id)
            self._inner.publish(event)


class TracedRepository:
    """Traces the reads; the write (done by the worker, not traced) passes straight through."""

    def __init__(self, inner: CalculationRepository, tracer: Tracer) -> None:
        self._inner = inner
        self._tracer = tracer

    def save(self, calculation: Calculation) -> RecordOutcome:
        return self._inner.save(calculation)

    def list_recent(self, limit: int, after: HistoryCursor | None) -> HistoryPage:
        with operation_span(self._tracer, OP_HISTORY_READ):
            return self._inner.list_recent(limit, after)
