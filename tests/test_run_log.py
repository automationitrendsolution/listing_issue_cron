"""What a person sees in the log."""

from __future__ import annotations

import re

import pytest

import run
from app import main as commands
from app.exceptions import (
    AccountChoiceError, AuthenticationError, ConfigurationError, DatabaseError,
    IncompleteDataError, IssueFormatError, LockError, NavigationError,
)
from app.processor import to_row
from app.run_log import describe_issues
from tests.conftest import make_violation


def read_log(tmp_path):
    return (tmp_path / "log" / "listing_issues.log").read_text(encoding="utf-8")


def test_success(monkeypatch, tmp_path):
    monkeypatch.setattr(commands, "dry_run", lambda *_a, **_k: [("Issues", "3 open")])
    assert run.main(["--dry-run"]) == 0
    text = read_log(tmp_path)
    assert "START    : Test run" in text and "RESULT   : SUCCESS" in text
    for line in text.splitlines():
        assert re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d IST \| INFO  \| Run      \| ", line)


@pytest.mark.parametrize("error", [
    AccountChoiceError, AuthenticationError, ConfigurationError, DatabaseError,
    IncompleteDataError, IssueFormatError, LockError, NavigationError,
])
def test_every_failure_says_what_to_do(monkeypatch, tmp_path, error):
    def fail(*_a, **_k):
        raise error("something\nbroke")

    monkeypatch.setattr(commands, "dry_run", fail)
    assert run.main(["--dry-run"]) == error.exit_code
    text = read_log(tmp_path)
    assert "RESULT   : FAILED" in text and "Problem  : something broke" in text
    assert f"Do this  : {error.advice}" in text
    assert "Traceback" not in text


def test_unexpected_error_keeps_the_technical_details(monkeypatch, tmp_path):
    monkeypatch.setattr(commands, "dry_run", lambda *_a, **_k: 1 / 0)
    assert run.main(["--dry-run"]) == 1
    text = read_log(tmp_path)
    assert "Traceback" in text and "Unexpected error: ZeroDivisionError" in text


def test_due_soon_lists_what_needs_action_first():
    review = make_violation("REVIEW")
    todo = make_violation("TODO", nextSteps={"buttonText": "Edit"})
    late = make_violation("LATE", priorityActionInfo={"daysRemaining": 0, "pastDueDate": True})
    lines = describe_issues([to_row(v, "ATVPDKIKX0DER") for v in (review, todo, late)])
    assert lines == [
        ("Issues", "3 open (Product safety 3)"),
        ("To do", "1 need action from you, 2 under review by Amazon"),
        ("Due soon", "TODO by 22 Dec 2026 - Edit"),
        ("", "REVIEW by 22 Dec 2026 - Under review"),
    ]


def test_no_issues_at_all():
    assert describe_issues([])[0] == ("Issues", "0 open")
