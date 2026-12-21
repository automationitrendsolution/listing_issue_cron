"""The Account Health > Product Policies page: opening it with a working session.

Read-only.  Nothing here clicks anything on the issues page itself.
"""

from __future__ import annotations

import time
from enum import Enum
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, Page

from .account_picker import AccountPicker
from .auth import is_showing_sign_in, is_sign_in_url, sign_in
from .browser import BrowserSession, safe_url
from .config import Settings
from .exceptions import AuthenticationError, NavigationError
from .logging_config import get_logger
from .selectors import Selectors

logger = get_logger("issues-page")

#: How long Amazon's sign-in redirects may take to bounce back.
REDIRECT_SETTLE_SECONDS = 30

_LOGIN_HINT = "Sign in by hand: uv run python run.py --login"


class SessionState(str, Enum):
    """What it took to reach the page."""

    REUSED = "saved session still valid"
    PASSWORD = "session had lapsed; the saved password was enough"


class IssuesPage:
    def __init__(self, session: BrowserSession, settings: Settings, selectors: Selectors) -> None:
        self.session = session
        self.settings = settings
        self.sel = selectors
        self.picker = AccountPicker(session, selectors, settings.account_marketplace)

    @property
    def page(self) -> Page:
        return self.session.page

    def open(self, *, allow_sign_in: bool = True) -> SessionState:
        """Load the issues page.

        Raises:
            AuthenticationError: A person has to sign in.
            NavigationError: Seller Central opened some other page.
        """
        state = SessionState.REUSED
        self.goto()

        if is_showing_sign_in(self.session, self.sel):
            if not allow_sign_in:
                self.session.capture_failure("signed-out")
                raise AuthenticationError(f"Seller Central is asking to sign in. {_LOGIN_HINT}")
            sign_in(self.session, self.settings, self.sel)
            state = SessionState.PASSWORD
            self.goto()
            if is_showing_sign_in(self.session, self.sel):
                self.session.capture_failure("still-signed-out")
                raise AuthenticationError(f"Still signed out after signing in. {_LOGIN_HINT}")

        if self.picker.is_showing():
            self.picker.choose()
            self.goto()
            if self.picker.is_showing():
                self.session.capture_failure("account-picker-again")
                raise AuthenticationError(
                    f"Seller Central asked for the account again after one was chosen. {_LOGIN_HINT}"
                )

        # Amazon sends users without permission to another page, silently.
        path = urlsplit(self.page.url).path.rstrip("/")
        if path != self.settings.issues_path.rstrip("/"):
            self.session.capture_failure("wrong-page")
            raise NavigationError(
                f"Expected the Product Policies page but Seller Central opened "
                f"{safe_url(self.page.url)}. Check that this user can view Account Health."
            )
        logger.info("Signed in; the Product Policies page is open (%s)", state.value)
        return state

    def goto(self) -> None:
        """Load the page, riding out Amazon's redirect through ``/ap/signin``.

        Even with a valid session, Seller Central often bounces a page load
        through sign-in and straight back.  Wait until the URL has left it, or
        a real sign-in form is showing.
        """
        logger.info("Opening the Product Policies page")
        logger.debug("Address: %s", safe_url(self.settings.issues_url))
        try:
            self.page.goto(self.settings.issues_url, wait_until="domcontentloaded")
        except PlaywrightError as exc:
            if "interrupted by another navigation" not in str(exc):
                raise NavigationError(f"Could not open the page: {exc}") from exc
            logger.debug("Amazon redirected during page load (session check); waiting for it")
        deadline = time.monotonic() + REDIRECT_SETTLE_SECONDS
        while time.monotonic() < deadline:
            try:
                self.page.wait_for_load_state("domcontentloaded", timeout=10_000)
            except PlaywrightError:
                pass
            if not is_sign_in_url(self.page.url):
                break
            if self.sel.present(self.page, "sign_in_marker", timeout_ms=1_000):
                break
            self.page.wait_for_timeout(500)
        try:
            self.page.wait_for_load_state("networkidle", timeout=15_000)
        except PlaywrightError:
            pass
