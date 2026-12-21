"""Collects every open issue from the data the page itself loads.

The page fetches ``/ahd/violations`` (the list, one page at a time) and
``/ahd/summary`` (how many issues each category has).  This listens to both,
clicks the list's next-page arrow until the end, and then checks the two
against each other, category by category.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as PlaywrightError, Page, Request

from .exceptions import IncompleteDataError, NavigationError
from .logging_config import get_logger
from .selectors import Selectors

logger = get_logger("feed")

VIOLATIONS_PATH = "/ahd/violations"
SUMMARY_PATH = "/ahd/summary"
#: How long each piece of data may take to arrive.
ARRIVAL_SECONDS = 60
MAX_PAGES = 200
#: How the page may spell "no token yet" when asking for the first page.
_NO_TOKEN = {"", "null", "undefined"}


@dataclass
class Collected:
    """A complete, verified read of the list."""

    violations: list[dict[str, Any]]
    marketplace_id: str
    #: Every category that was asked for, including those with no issues.
    categories: frozenset[str]
    #: First day Amazon's list covers; older issues drop off it by themselves.
    window_start: date
    counts: dict[str, int] = field(default_factory=dict)


class FeedListener:
    """Remembers the page's own list and summary requests as they finish."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self._requests: list[Request] = []
        page.on("requestfinished", self._on_finished)

    def _on_finished(self, request: Request) -> None:
        # The body is read later: reading inside the event handler can deadlock.
        if urlsplit(request.url).path in (VIOLATIONS_PATH, SUMMARY_PATH):
            self._requests.append(request)

    def summary(self) -> dict[str, Any]:
        return self._wait(SUMMARY_PATH, None)[1]

    def list_page(self, token: str | None) -> tuple[dict[str, list[str]], dict[str, Any]]:
        """Query and body of the list page that was asked for with ``token``."""
        return self._wait(VIOLATIONS_PATH, token)

    def _wait(self, path: str, token: str | None) -> tuple[dict[str, list[str]], dict[str, Any]]:
        for _ in range(ARRIVAL_SECONDS * 2):
            for request in reversed(self._requests):  # the newest answer wins
                parts = urlsplit(request.url)
                if parts.path != path:
                    continue
                query = parse_qs(parts.query, keep_blank_values=True)
                if path == VIOLATIONS_PATH and _token(query) != token:
                    continue
                return query, _body(request)
            self.page.wait_for_timeout(500)
        raise NavigationError(f"Amazon did not send {path} within {ARRIVAL_SECONDS}s.")


def collect(page: Page, listener: FeedListener, selectors: Selectors) -> Collected:
    """Read every page of the list and prove that nothing is missing.

    Raises:
        IncompleteDataError: The issues do not match Amazon's own counts.
        NavigationError: The data or the next-page arrow did not appear.
    """
    query, body = listener.list_page(None)
    categories = frozenset(
        name for value in query.get("metricNames", []) for name in value.split(",") if name
    )
    found: dict[str, dict[str, Any]] = {}
    first = body
    seen_tokens: set[str] = set()
    for number in range(1, MAX_PAGES + 1):
        violations = body.get("violations")
        if not isinstance(violations, list):
            raise NavigationError("Amazon's issue list has changed: it has no 'violations'.")
        logger.info("Page %d of the list: %d issue(s)", number, len(violations))
        for violation in violations:
            found[str(violation.get("violationId"))] = violation
        token = body.get("nextPageToken")
        if not token:
            break
        if token in seen_tokens:
            raise NavigationError("Amazon's issue list repeats the same page.")
        seen_tokens.add(token)
        arrow = selectors.find(page, "next_page", timeout_ms=10_000)
        if arrow is None:
            raise NavigationError("There are more issues but no next-page arrow ('next_page').")
        arrow.click()
        _, body = listener.list_page(token)
    else:
        raise NavigationError(f"The issue list did not end after {MAX_PAGES} pages.")

    still_open = [v for v in found.values() if v.get("status") == "Open"]
    if len(still_open) != len(found):
        logger.info("Ignoring %d issue(s) that are not open", len(found) - len(still_open))
    counts = _verify(still_open, categories, listener.summary())
    return Collected(
        violations=still_open,
        marketplace_id=str(first["marketplaceId"]),
        categories=categories,
        window_start=date.fromisoformat(first["startDate"]),
        counts=counts,
    )


def _verify(
    violations: list[dict[str, Any]], categories: frozenset[str], summary: dict[str, Any]
) -> dict[str, int]:
    metrics = summary.get("listingLevelMetrics") or {}
    if not categories or not metrics:
        raise IncompleteDataError("Amazon did not say how many issues there are, so the list "
                                  "cannot be checked. Nothing was saved.")
    # A category with issues that the list never asked for would go unnoticed.
    expected = {name: int(metric["defects"]["count"]) for name, metric in metrics.items()
                if name in categories}
    skipped = {name: metric["defects"]["count"] for name, metric in metrics.items()
               if name not in categories and int(metric["defects"]["count"])}
    if skipped:
        logger.warning("Categories with issues that this page does not list: %s", skipped)
    actual = Counter(str(v.get("metricName")) for v in violations)
    wrong = {name: f"Amazon says {expected.get(name, 0)}, read {actual.get(name, 0)}"
             for name in expected.keys() | actual.keys()
             if expected.get(name, 0) != actual.get(name, 0)}
    if wrong:
        raise IncompleteDataError(f"The issue counts do not match, so nothing was saved: {wrong}")
    logger.info("All %d issue(s) read; every category matches Amazon's count", len(violations))
    return {name: count for name, count in sorted(expected.items()) if count}


def _token(query: dict[str, list[str]]) -> str | None:
    value = query.get("nextPageToken", [""])[0]
    return None if value in _NO_TOKEN else value


def _body(request: Request) -> dict[str, Any]:
    try:
        response = request.response()
        if response is None or not response.ok:
            status = response.status if response else "no response"
            raise NavigationError(f"Amazon answered {urlsplit(request.url).path} with {status}.")
        body = response.json()
    except (PlaywrightError, ValueError) as exc:
        raise NavigationError(f"Could not read {urlsplit(request.url).path}: {exc}") from exc
    if not isinstance(body, dict):
        raise NavigationError(f"{urlsplit(request.url).path} is not in the expected format.")
    return body
