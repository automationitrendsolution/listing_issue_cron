"""Logging setup: a console stream and a daily file, in the same plain layout.

    2026-12-22 09:00:31 IST | INFO  | Amazon   | Page 1: 25 issues

Written for whoever reads the log.  Times are India time, whatever the server's
clock is set to.  Module names and line numbers appear only at LOG_LEVEL=DEBUG.
Passwords are masked, and page contents are never logged.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOGGER_NAME = "listing-issues"
LOG_FILE_NAME = "listing_issues.log"

#: India time.  It has no daylight saving, so a fixed offset is exact.
IST = timezone(timedelta(hours=5, minutes=30), "IST")

#: Logger name -> the part of the job, as shown in the log.
_AREAS = {
    "browser": "Browser",
    "auth": "Sign-in",
    "account-picker": "Sign-in",
    "issues-page": "Amazon",
    "selectors": "Amazon",
    "feed": "Amazon",
    "inspector": "Amazon",
    "processor": "Issues",
    "database": "Database",
}
_LEVELS = {"WARNING": "WARN", "CRITICAL": "FATAL"}

#: Patterns scrubbed from every log record.  Each keeps group 1 as the literal
#: prefix so the replacement stays readable.
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(://[^:/@\s]+:)[^@\s]+(@)"), r"\1***\2"),
    (
        re.compile(
            r"((?:password|passwd|pwd|secret|token|api[_-]?key|authorization)"
            r"\s*[=:]\s*)(?!\*)[^\s,;)'\"]+",
            re.IGNORECASE,
        ),
        r"\1***",
    ),
)


class RedactingFilter(logging.Filter):
    """Masks credential-shaped substrings in messages and arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: _redact(v) for k, v in record.args.items()}
            else:
                record.args = tuple(_redact(a) for a in record.args)
        return True


def _redact(value: object) -> object:
    if not isinstance(value, str):
        return value
    for pattern, replacement in _REDACTIONS:
        value = pattern.sub(replacement, value)
    return value


class ReadableFormatter(logging.Formatter):
    def __init__(self, *, detailed: bool = False) -> None:
        super().__init__()
        self.detailed = detailed

    def format(self, record: logging.LogRecord) -> str:
        stamp = datetime.fromtimestamp(record.created, IST).strftime("%Y-%m-%d %H:%M:%S IST")
        level = _LEVELS.get(record.levelname, record.levelname)
        area = _AREAS.get(record.name.rsplit(".", 1)[-1], "Run")
        line = f"{stamp} | {level:<5} | {area:<8} | {record.getMessage()}"
        if self.detailed:
            line += f"  [{record.module}:{record.lineno}]"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


def configure_logging(
    log_dir: Path,
    *,
    level: str = "INFO",
    retention_days: int = 14,
) -> logging.Logger:
    """Configure and return the ``listing-issues`` logger.

    Safe to call more than once; existing handlers are replaced.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    redactor = RedactingFilter()
    formatter = ReadableFormatter(detailed=logger.level <= logging.DEBUG)

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    stream.addFilter(redactor)
    logger.addHandler(stream)

    file_handler = logging.handlers.TimedRotatingFileHandler(
        log_dir / LOG_FILE_NAME,
        when="midnight",
        backupCount=retention_days,
        encoding="utf-8",
        utc=True,
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redactor)
    logger.addHandler(file_handler)

    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a child of the ``listing-issues`` logger."""
    return logging.getLogger(LOGGER_NAME if not name else f"{LOGGER_NAME}.{name}")
