"""Logging setup of the AWS entry points: the core JSON logging plus this package's loggers."""

import logging

from calculator_core.config.logging import configure_logging

PACKAGE_LOGGER = "calculator_aws"


def setup_logging(level: str) -> None:
    """JSON lines on stdout; `level` applies to the core and AWS application loggers only."""
    configure_logging(level)
    logging.getLogger(PACKAGE_LOGGER).setLevel(level)
