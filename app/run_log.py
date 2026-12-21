"""The start and result blocks of a run: what a person reads first in the log."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Sequence
from typing import Any

from .database import SaveResult
from .exceptions import ListingIssuesError
from .logging_config import get_logger

logger = get_logger("run")

_LINE = "=" * 70
#: "Due soon" in the result block means within this many days.
DUE_SOON_DAYS = 7
_MAX_LISTED = 10

#: Amazon's internal category names, in words.
CATEGORY_NAMES = {
    "ProductSafety": "Product safety",
    "FOOD_AND_PRODUCT_SAFETY": "Food and product safety",
    "AUTOMATED_BRAND_PROTECTION": "Brand protection",
    "IntellectualProperty": "Intellectual property",
    "ProductAuthenticity": "Product authenticity",
    "ProductCondition": "Product condition",
    "ListingPolicy": "Listing policy",
    "RESTRICTED_PRODUCTS": "Restricted products",
    "PRODUCT_REVIEW_ABUSE": "Product reviews",
    "POSITIVE_CUSTOMER_EXPERIENCE": "Customer experience",
    "REGULATORY_COMPLIANCE": "Regulatory compliance",
    "REPEAT_VIOLATOR": "Repeat violations",
}


def category_name(code: str) -> str:
    return CATEGORY_NAMES.get(code, code)


class RunLog:
    def __init__(self) -> None:
        self._started = time.monotonic()

    def start(self, what: str) -> None:
        logger.info(_LINE)
        logger.info("START    : %s", what)
        logger.info(_LINE)

    def success(self, lines: Sequence[tuple[str, str]]) -> None:
        self._block(logger.info, [("RESULT", "SUCCESS"), *lines, ("Time", self._took())])

    def failure(self, exc: BaseException) -> None:
        if isinstance(exc, ListingIssuesError):
            problem, advice = str(exc), exc.advice
        else:
            problem = f"Unexpected error: {type(exc).__name__}: {exc}"
            advice = "Send the lines above to a developer"
        self._block(logger.error, [
            ("RESULT", "FAILED"),
            ("Problem", _one_line(problem)),
            ("Do this", advice),
            ("Database", "Not changed. The data from the last good run is still there"),
            ("Time", self._took()),
        ])

    def _took(self) -> str:
        seconds = round(time.monotonic() - self._started)
        minutes, seconds = divmod(seconds, 60)
        return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"

    @staticmethod
    def _block(log: Any, lines: Sequence[tuple[str, str]]) -> None:
        log(_LINE)
        for label, text in lines:
            log("%-9s: %s", label, text)
        log(_LINE)


def describe_issues(rows: Sequence[dict[str, Any]]) -> list[tuple[str, str]]:
    """The issue lines of the result block."""
    categories = Counter(category_name(row["category"]) for row in rows)
    split = ", ".join(f"{name} {count}" for name, count in categories.most_common())
    review = sum(row["next_step"] == "Under review" for row in rows)
    lines = [
        ("Issues", f"{len(rows)} open" + (f" ({split})" if split else "")),
        ("To do", f"{len(rows) - review} need action from you, {review} under review by Amazon"),
    ]
    soon = sorted(
        (row for row in rows
         if row["due_date"] and not row["is_past_due"]
         and row["days_left"] is not None and row["days_left"] <= DUE_SOON_DAYS),
        key=lambda row: (row["due_date"], row["next_step"] == "Under review"),
    )
    for number, row in enumerate(soon[:_MAX_LISTED]):
        lines.append(("Due soon" if number == 0 else "",
                      f"{row['asin'] or row['issue_id']} by {row['due_date']:%d %b %Y}"
                      f" - {row['next_step'] or 'no next step shown'}"))
    if len(soon) > _MAX_LISTED:
        lines.append(("", f"... and {len(soon) - _MAX_LISTED} more"))
    return lines


def describe_save(result: SaveResult) -> tuple[str, str]:
    text = (f"Saved. {result.inserted} new, {result.updated} already known, "
            f"{result.resolved} resolved")
    if result.expired:
        text += f", {result.expired} too old for Amazon's list"
    return "Database", text


def _one_line(text: str, limit: int = 400) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."
