"""Turns Amazon's description of an issue into one table row."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from .exceptions import IssueFormatError
from .logging_config import get_logger

logger = get_logger("processor")

MARKETPLACES = {"ATVPDKIKX0DER": "United States", "A2EUQ1WTGCTBG2": "Canada",
                "A1F83G8C2ARO7P": "United Kingdom"}
_EPOCH = date(1970, 1, 1)
_MONEY = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)")


def to_row(violation: dict[str, Any], marketplace_id: str) -> dict[str, Any]:
    """One row for the table.

    Only the ID, category and date are essential.  Everything else differs
    between categories, so whatever Amazon leaves out is stored as NULL.
    """
    issue_id, category = violation.get("violationId"), violation.get("metricName")
    issue_date = _day(violation.get("impactDate"))
    if not issue_id or not category or issue_date is None:
        raise IssueFormatError(
            f"An issue has no ID, category or date (ID {issue_id!r}, category {category!r}). "
            "Amazon may have changed its data; nothing was saved."
        )

    entity = _dict(violation, "affectedEntity")
    asins, skus = _strings(entity.get("asins")), _strings(entity.get("skus"))
    action, reason = _dict(violation, "actionTaken"), _dict(violation, "reason")
    steps, priority = _dict(violation, "nextSteps"), _dict(violation, "priorityActionInfo")
    issues = violation.get("issueList") or [{}]
    details = _dict(issues[0], "parameters")
    planned = _planned(details.get("future_enforcements"))
    due_date = _day(violation.get("dueDate"))
    message = (_dict(violation, "viewDetails").get("contentList") or [None])[0]

    return {
        "issue_id": str(issue_id),
        "marketplace_id": marketplace_id,
        "marketplace": MARKETPLACES.get(marketplace_id, marketplace_id),
        "category": str(category),
        "issue_type": _text(issues[0].get("issueType")),
        "reason": _text(reason.get("reason")),
        "sub_reason": _text(violation.get("subReason")),
        "policy_name": _text(details.get("policy_name")),
        "policy_url": _text(reason.get("policyUrl")),
        "message": _text(message),
        "asin": asins[0] if asins else None,
        "all_asins": ", ".join(asins) or None,
        "sku": skus[0] if skus else None,
        "all_skus": ", ".join(skus) or None,
        "product_title": _text(entity.get("title")),
        "issue_date": issue_date,
        "due_date": due_date,
        # Without a due date Amazon still sends "0 days, past due": meaningless.
        "days_left": _int(priority.get("daysRemaining")) if due_date else None,
        "is_past_due": _bool(priority.get("pastDueDate")) if due_date else None,
        "website_removal_at": planned.get("website_rejected"),
        "inventory_removal_at": planned.get("inventory_removal"),
        "action_taken": _text(action.get("text")),
        "is_removed": _bool(action.get("isRemoved")),
        "protection_status": _text(_dict(violation, "listingProtection").get("status")),
        "at_risk_sales": _money(violation.get("gmsImpact")),
        "health_impact": _text(violation.get("ahrImpact")),
        "next_step": _text(steps.get("buttonText")),
        "submission_status": _status(steps.get("statusText")),
        "document_submitted_at": _millis(details.get("documentSubmissionTimestamp")),
    }


# -- helpers ------------------------------------------------------------------


def _dict(value: dict[str, Any], key: str) -> dict[str, Any]:
    inner = value.get(key)
    return inner if isinstance(inner, dict) else {}


def _strings(value: Any) -> list[str]:
    return [str(v).strip() for v in value if v] if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _status(value: Any) -> str | None:
    text = _text(value)
    return re.sub(r"^Status:\s*", "", text) if text else None


def _day(value: Any) -> date | None:
    """Amazon's ``{"timestamp": 20649}``: days since 1 January 1970."""
    days = _int(value.get("timestamp")) if isinstance(value, dict) else None
    if days is None:
        return None
    if not 10_000 < days < 60_000:  # 1997 to 2134
        raise IssueFormatError(f"Unexpected date value from Amazon: {value!r}")
    return _EPOCH + timedelta(days=days)


def _millis(value: Any) -> datetime | None:
    millis = _int(value)
    return _utc(millis / 1000) if millis else None


def _utc(seconds: float) -> datetime:
    """UTC without tzinfo: MySQL DATETIME has no zone."""
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).replace(tzinfo=None)


def _planned(value: Any) -> dict[str, datetime]:
    """Dates of the enforcement steps Amazon has scheduled, by step."""
    try:
        steps = json.loads(value) if value else []
        return {s["action"]: _utc(s["scheduledAt"]) for s in steps if s.get("scheduledAt")}
    except (TypeError, ValueError, KeyError, AttributeError):
        logger.warning("Could not read the scheduled enforcement dates of an issue")
        return {}


def _money(value: Any) -> Decimal | None:
    """``$47,378`` -> 47378; ``No sales in the past 12 months`` -> 0."""
    text = _text(value)
    if text is None:
        return None
    if text.lower().startswith("no sales"):
        return Decimal(0)
    match = _MONEY.fullmatch(text)
    if match is None:
        logger.warning("Did not understand the at-risk sales value %r; stored as NULL", text)
        return None
    return Decimal(match.group(1).replace(",", ""))
