"""Entry point `api`: serves the FastAPI application with Uvicorn over HTTPS on port 8443.

Run as `python -m calculator_aws.entrypoints.api`. An invalid configuration exits with
status 1 before any socket is opened, so the instance fails its health check.
"""

import logging
import os
import sys
import threading
from collections.abc import Mapping

import uvicorn

from calculator_aws.config.aws_root import API_PORT, load_api_runtime
from calculator_aws.config.logging_setup import setup_logging
from calculator_aws.config.tracing import setup_tracing
from calculator_aws.worker.alive import AliveReporter
from calculator_core.config.http_app import create_http_app
from calculator_core.domain.errors import ConfigurationError

logger = logging.getLogger(__name__)
# Longer than the idle timeout of the load balancer (60 s), so it never reuses a closed socket.
KEEP_ALIVE_SECONDS = 65
# The load balancer reaches the instance on its private address.
BIND_ADDRESS = "0.0.0.0"  # noqa: S104


def main(env: Mapping[str, str] = os.environ) -> int:
    setup_logging("INFO")
    try:
        tracing = setup_tracing(env)
        runtime = load_api_runtime(env, tracing)
    except ConfigurationError as error:
        logger.critical("Invalid configuration: %s", error)
        return 1
    setup_logging(runtime.container.settings.log_level)
    threading.Thread(
        target=AliveReporter().run_until, args=(threading.Event(),), daemon=True, name="alive"
    ).start()
    app = create_http_app(runtime.container)
    uvicorn.run(
        app if tracing is None else tracing.wrap_app(app),
        host=BIND_ADDRESS,
        port=API_PORT,
        ssl_certfile=runtime.certificate_file,
        ssl_keyfile=runtime.key_file,
        log_config=None,
        access_log=False,
        server_header=False,
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
