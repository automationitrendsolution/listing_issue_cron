"""Single-instance execution lock.

``flock`` on a dedicated file: the kernel releases it if the process is killed,
so a crashed run cannot wedge the schedule the way a stale PID file
would.  Production is Linux; the ``msvcrt`` branch exists only so the test
suite also runs on a Windows workstation.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from .exceptions import LockError
from .logging_config import get_logger

try:  # pragma: no cover - platform dependent
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt

logger = get_logger("lock")


def _try_lock(handle: IO[str]) -> None:
    """Take a non-blocking exclusive lock or raise ``OSError``."""
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:  # pragma: no cover - Windows
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)


def _unlock(handle: IO[str]) -> None:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    else:  # pragma: no cover - Windows
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _read_holder(lock_file: Path) -> str:
    try:
        return lock_file.read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


@contextmanager
def run_lock(lock_file: Path, *, enabled: bool = True) -> Iterator[None]:
    """Hold an exclusive lock for the duration of the block.

    Raises:
        LockError: If another process already holds the lock.
    """
    if not enabled:
        yield
        return

    lock_file.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_file.open("a+", encoding="utf-8")
    try:
        try:
            _try_lock(handle)
        except OSError as exc:
            raise LockError(
                f"Another run is in progress (lock {lock_file}, holder pid "
                f"{_read_holder(lock_file)}). Refusing to start a second run."
            ) from exc

        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        logger.debug("Acquired run lock %s", lock_file)
        try:
            yield
        finally:
            _unlock(handle)
            logger.debug("Released run lock %s", lock_file)
    finally:
        handle.close()
