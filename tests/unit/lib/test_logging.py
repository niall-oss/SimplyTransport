import io
import logging
import sys

import pytest
import structlog
from SimplyTransport.lib import opentelemetry
from SimplyTransport.lib.logging.logging import configure_logging


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def restore_logging(monkeypatch: pytest.MonkeyPatch):
    # configure_logging changes process-wide logging; leave structlog unconfigured for later tests
    monkeypatch.setattr(structlog, "is_configured", lambda: True)
    configured_loggers = [logging.getLogger(), logging.getLogger("urllib3.connectionpool")]
    saved = [(logger, logger.handlers[:], logger.level) for logger in configured_loggers]
    yield
    for logger, handlers, level in saved:
        logger.handlers[:] = handlers
        logger.setLevel(level)


def _console_output() -> str:
    console_handler = next(h for h in logging.getLogger().handlers if h.name == "default")
    record = logging.LogRecord("test", logging.WARNING, __file__, 1, "something happened", None, None)
    assert console_handler.formatter is not None
    return console_handler.formatter.format(record)


def test_configure_logging_attaches_otel_handler_created_after_import(monkeypatch: pytest.MonkeyPatch):
    handler = logging.NullHandler()
    monkeypatch.setattr(opentelemetry, "otel_log_handler", handler)

    configure_logging()

    assert handler in logging.getLogger().handlers


def test_console_output_has_no_colour_codes_when_stderr_is_redirected(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "stderr", io.StringIO())

    configure_logging()

    assert "\x1b[" not in _console_output()


def test_console_output_is_coloured_on_a_terminal(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "stderr", _Terminal())

    configure_logging()

    assert "\x1b[" in _console_output()
