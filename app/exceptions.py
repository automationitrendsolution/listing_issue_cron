"""Exception hierarchy: one type, and one exit code, per kind of failure."""

from __future__ import annotations


class ListingIssuesError(Exception):
    """Base class for every expected failure."""

    #: Whether retrying the same operation could plausibly succeed.
    transient: bool = False
    #: What the person reading the log should do.
    advice: str = "Send the lines above to a developer"
    #: Process exit code used when this error reaches the top level.
    exit_code: int = 1


class ConfigurationError(ListingIssuesError):
    """Missing or invalid configuration."""

    advice = "Correct that setting in the .env file"

    exit_code = 2


class AuthenticationError(ListingIssuesError):
    """The Seller Central session is missing, expired, or blocked by a challenge.

    Never retried: repeated automated attempts against sign-in, CAPTCHA or
    two-step verification are exactly what those controls exist to stop.
    """

    advice = "Sign in again with: uv run python run.py --login"

    exit_code = 3


class AccountChoiceError(AuthenticationError):
    """The login has several matching accounts and the right one is not ours to guess."""

    advice = "Put the exact account in ISSUES_URL in .env (see 'Several accounts' in the README)"


class NavigationError(ListingIssuesError):
    """Seller Central did not reach the expected page state."""

    advice = ("Usually temporary: run it again. If it keeps failing, look at the newest picture "
              "in data/screenshots")

    transient = True
    exit_code = 4


class IncompleteDataError(ListingIssuesError):
    """The issues read do not add up to what Amazon says there are."""

    advice = "Usually temporary: run it again. If it keeps failing, send this log to a developer"

    transient = True
    exit_code = 6


class IssueFormatError(ListingIssuesError):
    """An issue is missing something the table cannot do without."""

    advice = "Amazon changed its data format: send this log to a developer"

    exit_code = 7


class DatabaseError(ListingIssuesError):
    """MySQL failure.  The transaction was rolled back; existing rows are intact."""

    advice = "Check that the MySQL server is running and that the DB_ settings in .env are right"

    exit_code = 9


class LockError(ListingIssuesError):
    """Another run already holds the execution lock."""

    advice = "Wait for the other run to finish, then run it again"

    exit_code = 11
