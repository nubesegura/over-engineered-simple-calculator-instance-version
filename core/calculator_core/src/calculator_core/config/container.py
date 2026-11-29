"""Core composition root: wires the use cases to the outbound adapters.

Local in-memory adapters are the defaults. A cloud root passes its own adapters; any
default left in place outside `ENVIRONMENT=local` is a misconfiguration (it would lose
data or alerts), so it fails at start.
"""

from dataclasses import dataclass

from calculator_core.adapters.inbound.queue.handler import HistoryMessageHandler
from calculator_core.adapters.outbound.in_memory.liveness import AlwaysAlive
from calculator_core.adapters.outbound.in_memory.notifier import LoggingErrorNotifier
from calculator_core.adapters.outbound.in_memory.publisher import InMemoryEventPublisher
from calculator_core.adapters.outbound.in_memory.repository import InMemoryCalculationRepository
from calculator_core.adapters.outbound.in_memory.system import SystemClock, UuidGenerator
from calculator_core.adapters.outbound.in_memory.token_verifier import LocalTokenVerifier
from calculator_core.application.ports.outbound import (
    CalculationRepository,
    Clock,
    ErrorNotifier,
    EventPublisher,
    IdGenerator,
    TokenVerifier,
    WorkerLiveness,
)
from calculator_core.application.use_cases.list_history import ListHistory
from calculator_core.application.use_cases.perform_calculation import PerformCalculation
from calculator_core.application.use_cases.record_calculation import RecordCalculation
from calculator_core.config.settings import LOCAL_ENVIRONMENT, Settings
from calculator_core.domain.errors import ConfigurationError


@dataclass(frozen=True)
class Container:
    settings: Settings
    event_publisher: EventPublisher
    error_notifier: ErrorNotifier
    repository: CalculationRepository
    token_verifier: TokenVerifier
    worker_liveness: WorkerLiveness
    clock: Clock
    id_generator: IdGenerator
    perform_calculation: PerformCalculation
    list_history: ListHistory
    record_calculation: RecordCalculation
    history_message_handler: HistoryMessageHandler


def build_container(
    settings: Settings,
    *,
    event_publisher: EventPublisher | None = None,
    error_notifier: ErrorNotifier | None = None,
    repository: CalculationRepository | None = None,
    token_verifier: TokenVerifier | None = None,
    worker_liveness: WorkerLiveness | None = None,
    clock: Clock | None = None,
    id_generator: IdGenerator | None = None,
) -> Container:
    """Build the container once, at start. Missing adapters default to the local ones."""
    publisher = event_publisher or _local(settings, "event_publisher", InMemoryEventPublisher())
    notifier = error_notifier or _local(settings, "error_notifier", LoggingErrorNotifier())
    store = repository or _local(settings, "repository", InMemoryCalculationRepository())
    verifier = token_verifier or _local(
        settings, "token_verifier", LocalTokenVerifier(settings.cognito_app_client_id)
    )
    liveness = worker_liveness or _local(settings, "worker_liveness", AlwaysAlive())
    record = RecordCalculation(store)
    time_source = clock or SystemClock()
    ids = id_generator or UuidGenerator()
    return Container(
        settings=settings,
        event_publisher=publisher,
        error_notifier=notifier,
        repository=store,
        token_verifier=verifier,
        worker_liveness=liveness,
        clock=time_source,
        id_generator=ids,
        perform_calculation=PerformCalculation(publisher, time_source, ids),
        list_history=ListHistory(store),
        record_calculation=record,
        history_message_handler=HistoryMessageHandler(record),
    )


def _local[T](settings: Settings, name: str, adapter: T) -> T:
    if settings.environment != LOCAL_ENVIRONMENT:
        raise ConfigurationError(
            f"The local {name} is only allowed when ENVIRONMENT={LOCAL_ENVIRONMENT}."
        )
    return adapter
