"""Timezone-aware time handling.

Every timestamp is explicit about its zone; the server's local time is never
used, so the same report produces the same rows on any host.
"""

from __future__ import annotations

from datetime import datetime, timezone

UTC = timezone.utc


def now_utc() -> datetime:
    """Current instant, in UTC."""
    return datetime.now(tz=UTC)


def naive_utc(reference: datetime | None = None) -> datetime:
    """UTC wall-clock time without tzinfo, truncated to the second.

    MySQL ``DATETIME`` carries no offset, so every stored timestamp is UTC by
    convention and the zone is stripped here rather than left to the driver.
    """
    instant = reference or now_utc()
    return instant.astimezone(UTC).replace(tzinfo=None, microsecond=0)


def file_stamp(reference: datetime | None = None) -> str:
    """Compact UTC stamp used to prefix archived file names."""
    return (reference or now_utc()).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
