import copy
import logging.config
import sys

import litestar
import structlog
from SimplyTransport.lib import opentelemetry, settings


def provide_logger(logger_name: str) -> structlog.stdlib.BoundLogger:
    """
    Provides a logger with the specified name.

    Args:
        logger_name (str): The name of the logger.

    Returns:
        logging.Logger: The logger object.

    Raises:
        ValueError: If logger_name is empty or None.
    """
    if not logger_name:
        raise ValueError("Logger_name is required")

    logger: structlog.stdlib.BoundLogger = structlog.getLogger(logger_name)

    return logger


_OTEL_ATTRIBUTE_TYPES = (bool, str, int, float)
_STRUCTLOG_RECORD_EXTRAS = ("_logger", "_name", "_from_structlog")
# OTel records its own timestamp and severity
_STRUCTLOG_KEYS_NOT_EXPORTED = ("event", "level", "timestamp", "exc_info")


def _exc_info_tuple(exc_info: object):
    if exc_info is True:
        return sys.exc_info()
    if isinstance(exc_info, BaseException):
        return type(exc_info), exc_info, exc_info.__traceback__
    if isinstance(exc_info, tuple):
        return exc_info
    return None


def structlog_record_for_otel(record: logging.LogRecord) -> logging.LogRecord:
    """Rebuild a structlog record so OTel exports the event as the body and its keys as attributes."""
    # structlog hands stdlib the whole event dict as `msg`, which OTel would export as a JSON body
    if not isinstance(record.msg, dict):
        return record
    event_dict = record.msg
    otel_record = copy.copy(record)
    for extra in _STRUCTLOG_RECORD_EXTRAS:
        otel_record.__dict__.pop(extra, None)
    otel_record.msg = str(event_dict.get("event", ""))
    otel_record.args = None
    if event_dict.get("exc_info"):
        otel_record.exc_info = _exc_info_tuple(event_dict["exc_info"])
    for key, value in event_dict.items():
        if key in _STRUCTLOG_KEYS_NOT_EXPORTED or key in otel_record.__dict__:
            continue
        otel_record.__dict__[key] = value if isinstance(value, _OTEL_ATTRIBUTE_TYPES) else str(value)
    return otel_record


def configure_logging() -> None:
    """Route stdlib and structlog logs to the console and, when configured, OpenTelemetry. Safe to repeat."""
    # Supervisor and cron redirect stderr to log files, which shouldn't hold ANSI colour codes
    use_colors = sys.stderr.isatty()
    timestamper = structlog.processors.TimeStamper(fmt="%Y-%m-%d %H:%M:%S")
    pre_chain = [
        structlog.stdlib.add_log_level,
        structlog.stdlib.ExtraAdder(),
        timestamper,
        structlog.processors.StackInfoRenderer(),
    ]
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "standard": {
                    "()": structlog.stdlib.ProcessorFormatter,
                    "processors": [
                        structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                        structlog.dev.ConsoleRenderer(
                            colors=use_colors,
                            exception_formatter=structlog.dev.RichTracebackFormatter(
                                color_system="truecolor" if use_colors else None,
                                extra_lines=5,
                                suppress=[litestar],
                                max_frames=5,
                            ),
                        ),
                    ],
                    "foreign_pre_chain": pre_chain,
                },
            },
            "handlers": {
                "default": {
                    "level": settings.app.LOG_LEVEL,
                    "class": "logging.StreamHandler",
                    "formatter": "standard",
                },
            },
            "loggers": {
                "": {
                    "handlers": ["default"],
                    "level": settings.app.LOG_LEVEL,
                    "propagate": True,
                },
                "urllib3.connectionpool": {
                    "handlers": ["default"],
                    "level": "INFO",
                    "propagate": True,
                },
                # httpx logs every response at INFO; callers log the failures they care about
                "httpx": {
                    "level": "WARNING",
                },
            },
        }
    )

    # Read at call time: configure_opentelemetry() creates the handler after this module is imported
    otel_log_handler = opentelemetry.otel_log_handler
    if otel_log_handler is not None:
        otel_log_handler.setLevel(settings.app.LOG_LEVEL)
        otel_log_handler.addFilter(structlog_record_for_otel)
        logging.getLogger().addHandler(otel_log_handler)

    if structlog.is_configured():
        return
    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            timestamper,
            structlog.processors.StackInfoRenderer(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


def logging_setup() -> None:
    configure_logging()
    logger = provide_logger(__name__)
    logger.info(
        "Application starting",
        app_name=settings.app.NAME,
        app_version=settings.app.VERSION,
        app_env=settings.app.ENVIRONMENT,
        log_level=settings.app.LOG_LEVEL,
    )


def logging_shutdown() -> None:
    logger = provide_logger(__name__)
    logger.info(
        "Application shutting down",
        app_name=settings.app.NAME,
        app_version=settings.app.VERSION,
        app_env=settings.app.ENVIRONMENT,
        log_level=settings.app.LOG_LEVEL,
    )
    logging.shutdown()
