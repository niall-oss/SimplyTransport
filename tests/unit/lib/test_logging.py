import io
import logging
import sys

import pytest
import structlog
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from SimplyTransport.lib import opentelemetry
from SimplyTransport.lib.logging.logging import configure_logging, structlog_record_for_otel


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def restore_logging(monkeypatch: pytest.MonkeyPatch):
    # configure_logging changes process-wide logging; leave structlog unconfigured for later tests
    monkeypatch.setattr(structlog, "is_configured", lambda: True)
    configured_loggers = [
        logging.getLogger(),
        logging.getLogger("urllib3.connectionpool"),
        logging.getLogger("httpx"),
    ]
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


def _export_through_otel(log) -> tuple:
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    handler = LoggingHandler(logger_provider=provider)
    handler.addFilter(structlog_record_for_otel)
    stdlib_logger = logging.getLogger("SimplyTransport.test_otel")
    stdlib_logger.addHandler(handler)
    stdlib_logger.propagate = False
    stdlib_logger.setLevel(logging.INFO)
    try:
        log(stdlib_logger)
    finally:
        stdlib_logger.removeHandler(handler)
        stdlib_logger.propagate = True
    return tuple(log_data.log_record for log_data in exporter.get_finished_logs())


def _structlog_logger(stdlib_logger: logging.Logger) -> structlog.stdlib.BoundLogger:
    return structlog.wrap_logger(
        stdlib_logger,
        processors=[
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="%Y-%m-%d %H:%M:%S"),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
    )


def test_structlog_event_is_exported_as_message_with_keys_as_attributes():
    (record,) = _export_through_otel(
        lambda stdlib_logger: _structlog_logger(stdlib_logger).info("Found schedules", count=3, stop=object())
    )

    assert record.body == "Found schedules"
    assert record.attributes["count"] == 3
    assert isinstance(record.attributes["stop"], str)
    assert not {"_logger", "_name", "level", "timestamp", "event"} & set(record.attributes)


def test_structlog_exception_is_exported_with_its_traceback():
    def log(stdlib_logger: logging.Logger) -> None:
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            _structlog_logger(stdlib_logger).exception("Import failed")

    (record,) = _export_through_otel(log)

    assert record.body == "Import failed"
    assert record.attributes["exception.type"] == "RuntimeError"


def test_stdlib_log_is_exported_unchanged():
    (record,) = _export_through_otel(lambda stdlib_logger: stdlib_logger.warning("%s failed", "fetch"))

    assert record.body == "fetch failed"


def test_successful_httpx_requests_are_not_logged():
    configure_logging()

    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert logging.getLogger("httpx").isEnabledFor(logging.WARNING)
