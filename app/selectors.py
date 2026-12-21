"""Selector catalogue and resolution helpers.

Amazon changes Seller Central's markup without notice, so every element is
addressed by an ordered list of *candidate* selectors loaded from
``config/selectors.json``.  Fixing a broken run is a config edit, not a code
change.  A candidate may contain ``{label}``, filled in from configuration
(for example the marketplace "United States").
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from time import monotonic, sleep
from typing import Union

from playwright.sync_api import Locator, Page

from .exceptions import ConfigurationError
from .logging_config import get_logger

logger = get_logger("selectors")

Scope = Union[Page, Locator]

#: Default search budget, and the pause between passes over the candidates.
CANDIDATE_TIMEOUT_MS = 2_500
_POLL_SECONDS = 0.2


@lru_cache(maxsize=4)
def load_selectors(path: Path) -> dict[str, tuple[str, ...]]:
    """Load the selector catalogue, ignoring ``_``-prefixed comment keys."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigurationError(f"Selector file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"Selector file {path} is not valid JSON: {exc}") from exc

    catalogue: dict[str, tuple[str, ...]] = {}
    for key, value in raw.items():
        if key.startswith("_"):
            continue
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigurationError(
                f"Selector entry {key!r} in {path} must be a list of selector strings"
            )
        catalogue[key] = tuple(value)
    return catalogue


class Selectors:
    """Resolves named elements on a page (or inside a row) from the catalogue."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.catalogue = load_selectors(path)

    def candidates(self, name: str, label: str | None = None) -> tuple[str, ...]:
        try:
            raw = self.catalogue[name]
        except KeyError as exc:
            raise ConfigurationError(
                f"No selector candidates configured for {name!r} in {self.path}"
            ) from exc
        if label is None:
            return raw
        # Labels come from .env, not from Amazon; quotes would break the selector.
        safe = label.replace('"', "").replace("'", "")
        return tuple(candidate.replace("{label}", safe) for candidate in raw)

    def find(
        self,
        scope: Scope,
        name: str,
        *,
        timeout_ms: int = CANDIDATE_TIMEOUT_MS,
        label: str | None = None,
    ) -> Locator | None:
        """The first candidate for ``name`` that becomes visible, else None.

        ``timeout_ms`` is the budget for the whole search.  Every pass checks
        *all* candidates without waiting, then pauses briefly; so every
        candidate gets a chance even under a short budget, and a ready page
        answers immediately.
        """
        deadline = monotonic() + timeout_ms / 1000
        selectors = self.candidates(name, label)

        while True:
            for selector in selectors:
                try:
                    # Inside the try: a malformed selector raises on construction,
                    # and one bad entry must not take the whole list down.
                    locator = scope.locator(selector).first
                    if locator.is_visible():
                        logger.debug("Matched %s via %r", name, selector)
                        return locator
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Selector %r for %s raised %s", selector, name, exc)
            if monotonic() >= deadline:
                break
            sleep(min(_POLL_SECONDS, max(0.0, deadline - monotonic())))

        logger.debug("No candidate for %s became visible within %d ms", name, timeout_ms)
        return None

    def present(self, scope: Scope, name: str, *, timeout_ms: int = 1_000,
                label: str | None = None) -> bool:
        return self.find(scope, name, timeout_ms=timeout_ms, label=label) is not None

    def all(self, scope: Scope, name: str) -> list[Locator]:
        """Every visible match of the first candidate that matches anything."""
        for selector in self.candidates(name):
            try:
                items = [item for item in scope.locator(selector).all() if item.is_visible()]
            except Exception as exc:  # noqa: BLE001
                logger.debug("Selector %r for %s raised %s", selector, name, exc)
                continue
            if items:
                return items
        return []
