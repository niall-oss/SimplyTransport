import logging

import pytest
import structlog
from SimplyTransport.lib import opentelemetry
from SimplyTransport.lib.logging.logging import logging_setup


@pytest.fixture
def otel_handler(monkeypatch: pytest.MonkeyPatch):
    handler = logging.NullHandler()
    monkeypatch.setattr(opentelemetry, "otel_log_handler", handler)
    # logging_setup changes process-wide logging; keep structlog unconfigured so caplog tests still pass
    monkeypatch.setattr(structlog, "is_configured", lambda: True)
    configured_loggers = [logging.getLogger(), logging.getLogger("urllib3.connectionpool")]
    saved = [(logger, logger.handlers[:], logger.level) for logger in configured_loggers]
    yield handler
    for logger, handlers, level in saved:
        logger.handlers[:] = handlers
        logger.setLevel(level)


def test_logging_setup_attaches_otel_handler_created_after_import(otel_handler: logging.Handler):
    logging_setup()

    assert otel_handler in logging.getLogger().handlers
