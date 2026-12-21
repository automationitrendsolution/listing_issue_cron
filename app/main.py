"""What each command does: run, dry run, sign in, check the session, inspect the page."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from .auth import is_showing_sign_in, sign_in_interactive
from .browser import BrowserSession
from .config import DatabaseConfig, Settings
from .database import IssueRepository
from .exceptions import AuthenticationError, ListingIssuesError
from .feed import Collected, FeedListener, collect
from .inspector import ResponseRecorder, inspect, wait_until_stable
from .issues_page import IssuesPage
from .logging_config import IST, get_logger
from .processor import to_row
from .run_log import category_name, describe_issues, describe_save
from .selectors import Selectors
from .timeutils import file_stamp, now_utc

logger = get_logger("main")

LAST_LOGIN_FILE = "last_login.txt"
SESSION_LOG = "session_checks.log"
#: A failed read is tried once more, in a fresh browser.
READ_ATTEMPTS = 2


def run(
    settings: Settings, database: DatabaseConfig, *, headless: bool | None = None
) -> list[tuple[str, str]]:
    """Read every issue and save them.  Returns the lines for the result block."""
    logger.info("Step 1 of 3: Connect to the database")
    repository = IssueRepository.connect(database)
    try:
        repository.prepare()  # before the browser: a bad login should fail fast
        logger.info("Step 2 of 3: Read the issues from Amazon")
        collected, rows = read_issues(settings, headless=headless)
        logger.info("Step 3 of 3: Save to the database")
        result = repository.save(
            rows,
            marketplace_id=collected.marketplace_id,
            categories=collected.categories,
            window_start=collected.window_start,
            now=now_utc().replace(tzinfo=None, microsecond=0),
        )
    finally:
        repository.dispose()
    return [*describe_issues(rows), describe_save(result)]


def dry_run(settings: Settings, *, headless: bool | None = None) -> list[tuple[str, str]]:
    """Read every issue, show them and write a CSV.  Never opens the database."""
    collected, rows = read_issues(settings, headless=headless)
    path = settings.preview_dir / f"{file_stamp()}_issues.csv"
    _write_csv(path, rows)
    _print_preview(rows)
    return [*describe_issues(rows), ("Database", "Not changed: this was only a test"),
            ("File", str(path))]


def read_issues(
    settings: Settings, *, headless: bool | None = None
) -> tuple[Collected, list[dict[str, Any]]]:
    selectors = Selectors(settings.selectors_file)
    for attempt in range(1, READ_ATTEMPTS + 1):
        try:
            with BrowserSession(settings, headless=headless) as session:
                listener = FeedListener(session.page)
                IssuesPage(session, settings, selectors).open()
                wait_until_stable(session.page)
                collected = collect(session.page, listener, selectors)
            break
        except ListingIssuesError as exc:
            if not exc.transient or attempt == READ_ATTEMPTS:
                raise
            logger.warning("That did not work: %s", exc)
            logger.info("Trying once more")
    return collected, [to_row(v, collected.marketplace_id) for v in collected.violations]


def login(settings: Settings, *, headed: bool) -> None:
    """Sign-in by a person.  The session is saved in ``SESSION_DIR``."""
    selectors = Selectors(settings.selectors_file)
    with BrowserSession(settings, headless=not headed) as session:
        page = IssuesPage(session, settings, selectors)
        page.goto()
        if headed:
            print("\n" + "=" * 72)
            print("A browser window has opened. In it:")
            print("  1. Sign in to Seller Central (email, password, code).")
            print("     Tick 'Keep me signed in' and \"Don't require a code on this browser\".")
            print("  2. If 'Select an account' appears, leave it: this tool picks "
                  f"'{settings.account_marketplace}'.")
            print("Then come back here and press Enter. Do NOT close the browser window.")
            print("=" * 72)
            try:
                input("Press Enter once you are signed in... ")
            except EOFError as exc:
                raise AuthenticationError(
                    "This needs a terminal you can type in. Open one and run --login there."
                ) from exc
            if not session.is_open:
                raise AuthenticationError(
                    "The browser window was closed too early. Run --login again and leave it open."
                )
        elif is_showing_sign_in(session, selectors):
            sign_in_interactive(session, settings, selectors)

        page.open(allow_sign_in=False)
        _last_login(settings).write_text(now_utc().isoformat(), encoding="utf-8")
    print("\nOK: signed in, and the Product Policies page opens.")


def check_session(settings: Settings, *, headless: bool | None = None) -> str:
    """Can the page be opened right now with nobody present?  Logs the answer."""
    selectors = Selectors(settings.selectors_file)
    age = _session_age(settings)
    try:
        with BrowserSession(settings, headless=headless) as session:
            result = "OK     | " + IssuesPage(session, settings, selectors).open().value
    except ListingIssuesError as exc:
        _record_check(settings, age, f"FAILED | {type(exc).__name__}: {exc}")
        raise
    _record_check(settings, age, result)
    return f"{result} (signed in {age} ago)"


def inspect_page(settings: Settings, *, headless: bool | None = None) -> Path:
    """Save the page's structure and background data to ``INSPECT_DIR``."""
    selectors = Selectors(settings.selectors_file)
    with BrowserSession(settings, headless=headless) as session:
        recorder = ResponseRecorder(session.page)
        IssuesPage(session, settings, selectors).open()
        return inspect(session.page, recorder, selectors, settings.inspect_dir)


# -- helpers ------------------------------------------------------------------


def _write_csv(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    # utf-8-sig: Excel needs the marker to show non-English characters.
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else ["issue_id"])
        writer.writeheader()
        writer.writerows(rows)


def _print_preview(rows: Sequence[dict[str, Any]]) -> None:
    print(f"\n{'Category':<22} {'ASIN':<11} {'Raised':<10} {'Due':<10} {'Left':>4} "
          f"{'At risk $':>10}  {'Action taken':<27} Next step")
    for r in sorted(rows, key=lambda r: (r["category"], str(r["due_date"]))):
        print(f"{category_name(r['category'])[:22]:<22} {r['asin'] or '-':<11} {r['issue_date']!s:<10} "
              f"{r['due_date'] or '-'!s:<10} {'-' if r['days_left'] is None else r['days_left']:>4} "
              f"{'-' if r['at_risk_sales'] is None else r['at_risk_sales']:>10}  "
              f"{(r['action_taken'] or '-')[:27]:<27} {r['next_step'] or '-'}")
    print()


def _last_login(settings: Settings) -> Path:
    return settings.state_dir / LAST_LOGIN_FILE


def _session_age(settings: Settings) -> str:
    try:
        signed_in = datetime.fromisoformat(_last_login(settings).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return "unknown time"
    minutes = int((now_utc() - signed_in).total_seconds() // 60)
    return f"{minutes // 60}h {minutes % 60:02d}m"


def _record_check(settings: Settings, age: str, result: str) -> None:
    line = f"{now_utc().astimezone(IST):%Y-%m-%d %H:%M:%S} IST | {age} after sign-in | {' '.join(result.split())}\n"
    with (settings.log_dir / SESSION_LOG).open("a", encoding="utf-8") as handle:
        handle.write(line)
