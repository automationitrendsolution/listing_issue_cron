"""Exception hierarchy: one type, and one exit code, per kind of failure."""

from __future__ import annotations


class ListingIssuesError(Exception):
    """Base class for every expected failure."""

    #: Whether retrying the same operation could plausibly succeed.
    transient: bool = False
    #: Process exit code used when this error reaches the top level.
    exit_code: int = 1


class ConfigurationError(ListingIssuesError):
    """Missing or invalid configuration."""

    exit_code = 2


class AuthenticationError(ListingIssuesError):
    """The Seller Central session is missing, expired, or blocked by a challenge.

    Never retried: repeated automated attempts against sign-in, CAPTCHA or
    two-step verification are exactly what those controls exist to stop.
    """

    exit_code = 3


class NavigationError(ListingIssuesError):
    """Seller Central did not reach the expected page state."""

    transient = True
    exit_code = 4


class IncompleteDataError(ListingIssuesError):
    """The issues read do not add up to what Amazon says there are."""

    transient = True
    exit_code = 6


class IssueFormatError(ListingIssuesError):
    """An issue is missing something the table cannot do without."""

    exit_code = 7


class DatabaseError(ListingIssuesError):
    """MySQL failure.  The transaction was rolled back; existing rows are intact."""

    exit_code = 9


class LockError(ListingIssuesError):
    """Another run already holds the execution lock."""

    exit_code = 11
