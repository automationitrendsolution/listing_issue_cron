#!/usr/bin/env python3
"""Listing issue cron -- command-line entry point.

Reads every open issue on Amazon's Account Health > Product Policies page and
saves them to MySQL.  It never changes anything on Amazon.

    python run.py                    read all issues and save them (what cron runs)
    python run.py --dry-run          read and show them; the database is not opened
    python run.py --login            sign in once, by a person
    python run.py --check-session    can the page be opened with nobody present?
    python run.py --inspect-page     save the page's structure to data/inspect/

Add --headed to watch the browser.

Exit codes: 0 success, 1 unexpected, 2 configuration, 3 a person must sign in,
4 page not as expected, 6 incomplete read (nothing saved), 7 unknown issue
format (nothing saved), 9 database, 11 another run in progress, 130 interrupted.
"""

from __future__ import annotations

import argparse
import os
import sys

from app import main as commands
from app.config import load_database_config, load_settings
from app.exceptions import ConfigurationError, ListingIssuesError
from app.logging_config import configure_logging, get_logger
from app.run_log import RunLog
from app.runlock import run_lock


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true",
                       help="Read and show the issues, and write a CSV. Never opens the database.")
    modes.add_argument("--login", action="store_true", help="Sign in by hand and save the session.")
    modes.add_argument("--check-session", action="store_true",
                       help="Open the page unattended; result goes to logs/session_checks.log.")
    modes.add_argument("--inspect-page", action="store_true",
                       help="Save the page's structure and background data to data/inspect/.")
    parser.add_argument("--headed", action="store_true", help="Show the browser window.")
    return parser


def _has_display() -> bool:
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def main(argv: list[str] | None = None) -> int:
    # The browser profile is a live Amazon session: keep new files private.
    os.umask(0o077)
    args = build_parser().parse_args(argv)
    # Product titles may hold characters an old Windows console cannot show.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return exc.exit_code

    settings.ensure_directories()
    configure_logging(settings.log_dir, level=settings.log_level,
                      retention_days=settings.log_retention_days)
    logger = get_logger("cli")
    headless = False if args.headed else None
    log = RunLog()
    try:
        # One at a time: two Chromiums cannot share the saved profile.
        with run_lock(settings.lock_file):
            if args.login:
                commands.login(settings, headed=args.headed or _has_display())
            elif args.check_session:
                print(commands.check_session(settings, headless=headless))
            elif args.dry_run:
                log.start("Test run: read Amazon's policy issues, save nothing")
                log.success(commands.dry_run(settings, headless=headless))
            elif args.inspect_page:
                print(f"Saved to: {commands.inspect_page(settings, headless=headless)}")
            else:
                log.start("Read Amazon's policy issues and save them to the database")
                log.success(commands.run(settings, load_database_config(), headless=headless))
    except ListingIssuesError as exc:
        logger.debug("%s", type(exc).__name__, exc_info=True)
        log.failure(exc)
        return exc.exit_code
    except KeyboardInterrupt:
        logger.warning("Stopped by hand")
        return 130
    except Exception as exc:  # noqa: BLE001
        logger.exception("Technical details:")
        log.failure(exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
