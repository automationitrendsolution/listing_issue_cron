"""Logging setup.

Two sinks: a console stream (captured by the scheduler into
``logs/scheduler-output.log``) and a
rotating file under ``LOG_DIR``.  A redaction filter is installed on both so a
stray DSN or password can never reach disk.  Page contents are never logged --
only file names and counts.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
import sys
import time
from pathlib import Path

LOGGER_NAME = "listing-issues"
LOG_FILE_NAME = "listing_issues.log"

_CONSOLE_FORMAT = "%(asctime)sZ %(levelname)-8s %(name)s | %(message)s"
_FILE_FORMAT = "%(asctime)sZ %(levelname)-8s %(name)s [%(process)d] %(module)s:%(lineno)d | %(message)s"


def _utc_formatter(fmt: str) -> logging.Formatter:
    """Log timestamps in UTC, matching the UTC values stored in MySQL."""
    formatter = logging.Formatter(fmt)
    formatter.converter = time.gmtime
    return formatter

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


def configure_logging(
    log_dir: Path,
    *,
    level: str = "INFO",
    retention_days: int = 14,
    console_level: str | None = None,
) -> logging.Logger:
    """Configure and return the ``listing-issues`` logger.

    Args:
        console_level: Minimum level echoed to stdout.  Cron runs pass
            ``WARNING`` (``--quiet``) so the scheduler output holds only problems while
            the full record goes to ``listing_issues.log``.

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

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(_utc_formatter(_CONSOLE_FORMAT))
    stream.setLevel(console_level or level)
    stream.addFilter(redactor)
    logger.addHandler(stream)

    file_handler = logging.handlers.TimedRotatingFileHandler(
        log_dir / LOG_FILE_NAME,
        when="midnight",
        backupCount=retention_days,
        encoding="utf-8",
        utc=True,
    )
    file_handler.setFormatter(_utc_formatter(_FILE_FORMAT))
    file_handler.addFilter(redactor)
    logger.addHandler(file_handler)

    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a child of the ``listing-issues`` logger."""
    return logging.getLogger(LOGGER_NAME if not name else f"{LOGGER_NAME}.{name}")
