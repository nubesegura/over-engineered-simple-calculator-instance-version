"""Entry point `worker`: runs the history worker loop until SIGTERM or instance termination.

Run as `python -m calculator_aws.entrypoints.worker`. An invalid configuration exits with
status 1 so the service manager restarts it and the heartbeat alarm fires.
"""

import logging
import os
import sys
import threading
from collections.abc import Mapping

from calculator_aws.config.aws_root import load_worker_runtime
from calculator_aws.config.logging_setup import setup_logging
from calculator_aws.worker.drain import install_signal_handlers
from calculator_aws.worker.loop import WorkerLoop
from calculator_core.domain.errors import ConfigurationError

logger = logging.getLogger(__name__)


def main(env: Mapping[str, str] = os.environ) -> int:
    setup_logging("INFO")
    try:
        runtime = load_worker_runtime(env)
    except ConfigurationError as error:
        logger.critical("Invalid configuration: %s", error)
        return 1
    setup_logging(runtime.container.settings.log_level)
    stop = threading.Event()
    install_signal_handlers(stop)
    WorkerLoop(
        queue=runtime.queue,
        handle=runtime.container.history_message_handler.handle,
        beat=runtime.heartbeat.beat,
        lifecycle=runtime.lifecycle,
        metadata=runtime.metadata,
        stop=stop,
    ).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
