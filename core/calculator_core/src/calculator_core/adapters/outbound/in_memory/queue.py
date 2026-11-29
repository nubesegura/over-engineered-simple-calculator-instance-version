import json
from collections.abc import Callable

from calculator_core.domain.events import CalculationPerformed


class InMemoryEventQueue:
    """Local stand-in for the bus rule plus the history queue.

    It is an event publisher that keeps each event as the JSON body a real queue would
    hold (the bus envelope with `source`, `detail-type` and `detail`).
    """

    def __init__(self) -> None:
        self.bodies: list[str] = []

    def publish(self, event: CalculationPerformed) -> None:
        self.bodies.append(
            json.dumps(
                {
                    "source": event.source,
                    "detail-type": event.detail_type,
                    "detail": event.to_detail(),
                }
            )
        )

    def deliver(self, handle: Callable[[str], bool]) -> int:
        """Hand every queued body to `handle` once; return how many were handled.

        A body whose handler returns False stays queued, like a message that is not deleted.
        """
        pending, self.bodies = self.bodies, []
        kept = [body for body in pending if not handle(body)]
        self.bodies = kept + self.bodies
        return len(pending) - len(kept)
