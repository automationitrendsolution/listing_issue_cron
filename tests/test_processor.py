from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest

from app.exceptions import IssueFormatError
from app.processor import to_row
from tests.conftest import make_violation

US = "ATVPDKIKX0DER"


def test_every_field_of_a_full_issue():
    row = to_row(make_violation(), US)
    assert row["marketplace"] == "United States"
    assert (row["asin"], row["sku"], row["all_skus"]) == ("B0TEST", "SKU1", "SKU1, SKU2")
    assert (row["issue_date"], row["due_date"]) == (date(2026, 8, 19), date(2026, 12, 22))
    assert (row["days_left"], row["is_past_due"], row["is_removed"]) == (1, False, False)
    assert row["at_risk_sales"] == Decimal(47378)
    assert row["submission_status"] == "Your submission is under review."
    assert row["website_removal_at"] == datetime(2026, 12, 22, 19, 52, 27)
    assert row["inventory_removal_at"] == datetime(2027, 1, 21, 19, 52, 27)
    assert row["document_submitted_at"] == datetime(2026, 9, 2, 19, 43, 33)


def test_an_issue_with_only_the_essentials():
    row = to_row({"violationId": "x", "metricName": "ProductCondition",
                  "impactDate": {"timestamp": 20684}}, US)
    filled = {k for k, v in row.items() if v is not None}
    assert filled == {"issue_id", "marketplace_id", "marketplace", "category", "issue_date"}


def test_no_due_date_means_no_countdown():
    row = to_row(make_violation(dueDate=None, priorityActionInfo={"daysRemaining": 0,
                                                                  "pastDueDate": True}), US)
    assert (row["due_date"], row["days_left"], row["is_past_due"]) == (None, None, None)


@pytest.mark.parametrize("missing", ["violationId", "metricName", "impactDate"])
def test_missing_essentials_stop_the_run(missing):
    with pytest.raises(IssueFormatError):
        to_row(make_violation(**{missing: None}), US)


@pytest.mark.parametrize(("text", "value"), [
    ("No sales in the past 12 months", Decimal(0)), ("$1,234.50", Decimal("1234.50")),
    ("$1.2K", None), ("Unknown", None), (None, None),
])
def test_at_risk_sales(text, value):
    assert to_row(make_violation(gmsImpact=text), US)["at_risk_sales"] == value


def test_a_date_in_another_unit_is_not_guessed():
    with pytest.raises(IssueFormatError):
        to_row(make_violation(impactDate={"timestamp": 1788378213612}), US)
