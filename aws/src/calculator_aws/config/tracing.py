"""OpenTelemetry setup of the API process (prod only).

Called only from the `api` entry point. Environment variables (documented with the others at
the top of `aws_root.py`): `OTEL_SDK_DISABLED` and `OTEL_TRACES_SAMPLER_ARG`.

Spans are queued and exported by a background thread to the OTLP listener of the CloudWatch
agent on the loopback address, so a slow or failing exporter never delays or fails a request.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from starlette.types import ASGIApp

from calculator_aws.config.tracing_instrumentation import (
    TracedEventPublisher,
    TracedRepository,
    TracedTokenVerifier,
    TracingMiddleware,
)
from calculator_core.application.ports.outbound import (
    CalculationRepository,
    EventPublisher,
    TokenVerifier,
)
from calculator_core.domain.errors import ConfigurationError

OTLP_ENDPOINT = "http://127.0.0.1:4318/v1/traces"
EXPORT_TIMEOUT_SECONDS = 2
SERVICE_NAME = "calculator-api"
TRACER_NAME = "calculator_aws"
DEFAULT_SAMPLING_RATIO = 0.05
PROD_ENVIRONMENT = "prod"


@dataclass(frozen=True)
class TracingSettings:
    sampling_ratio: float = DEFAULT_SAMPLING_RATIO

    def __post_init__(self) -> None:
        if not 0.0 <= self.sampling_ratio <= 1.0:
            raise ConfigurationError("OTEL_TRACES_SAMPLER_ARG must be a number from 0 to 1.")


class Tracing:
    """Tracer provider plus the decorators that put spans on the request path."""

    def __init__(self, settings: TracingSettings, exporter: SpanExporter | None = None) -> None:
        # A rate-limited root decision is kept for remote parents too: the load balancer header
        # carries a trace id but no sampling decision, and must not switch tracing off.
        ratio = TraceIdRatioBased(settings.sampling_ratio)
        self._provider = TracerProvider(
            sampler=ParentBased(root=ratio, remote_parent_not_sampled=ratio),
            resource=Resource.create({"service.name": SERVICE_NAME}),
        )
        self._provider.add_span_processor(
            BatchSpanProcessor(
                exporter or OTLPSpanExporter(endpoint=OTLP_ENDPOINT, timeout=EXPORT_TIMEOUT_SECONDS)
            )
        )
        self._tracer = self._provider.get_tracer(TRACER_NAME)

    def wrap_app(self, app: ASGIApp) -> ASGIApp:
        return TracingMiddleware(app, self._tracer)

    def wrap_token_verifier(self, verifier: TokenVerifier) -> TokenVerifier:
        return TracedTokenVerifier(verifier, self._tracer)

    def wrap_event_publisher(self, publisher: EventPublisher) -> EventPublisher:
        return TracedEventPublisher(publisher, self._tracer)

    def wrap_repository(self, repository: CalculationRepository) -> CalculationRepository:
        return TracedRepository(repository, self._tracer)

    def flush(self) -> bool:
        return self._provider.force_flush()


def setup_tracing(
    env: Mapping[str, str] = os.environ, exporter: SpanExporter | None = None
) -> Tracing | None:
    """Return the tracing, or None when it is disabled (dev, local, or the flag set to true)."""
    if _disabled(env) or env.get("ENVIRONMENT", "") != PROD_ENVIRONMENT:
        return None
    return Tracing(TracingSettings(_ratio(env)), exporter)


def _disabled(env: Mapping[str, str]) -> bool:
    value = env.get("OTEL_SDK_DISABLED", "").strip().lower()
    if value not in ("", "true", "false"):
        raise ConfigurationError("OTEL_SDK_DISABLED must be true or false.")
    return value == "true"


def _ratio(env: Mapping[str, str]) -> float:
    text = env.get("OTEL_TRACES_SAMPLER_ARG", "").strip()
    if not text:
        return DEFAULT_SAMPLING_RATIO
    try:
        return float(text)
    except ValueError:
        raise ConfigurationError("OTEL_TRACES_SAMPLER_ARG must be a number from 0 to 1.") from None
