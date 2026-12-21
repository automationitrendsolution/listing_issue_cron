"""Playwright browser lifecycle.

Uses a *persistent* Chromium profile (``SESSION_DIR``) so that a sign-in a
person completed once -- including Amazon's two-step verification -- is
reused by later headless runs.  Nothing here automates those challenges; it
only reuses a session a person established.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import TracebackType
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from .config import Settings
from .exceptions import NavigationError
from .logging_config import get_logger
from .timeutils import file_stamp

logger = get_logger("browser")

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def safe_url(url: str) -> str:
    """Scheme, host and path only.

    Amazon's sign-in redirects carry tokens in the query string; logging the
    raw URL would write a live credential to disk.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable url>"
    if not parts.scheme and not parts.netloc:
        return url.split("?", 1)[0]
    trimmed = f"{parts.scheme}://{parts.netloc}{parts.path}"
    return f"{trimmed}?<query redacted>" if parts.query else trimmed


class BrowserSession:
    """Owns the Playwright driver, the persistent context and the page.

    Always use it as a context manager: ``__exit__`` closes Chromium even when
    the body raised, so a failed run never leaks a browser process.
    """

    def __init__(self, config: Settings, *, headless: bool | None = None) -> None:
        self.config = config
        self.headless = config.headless if headless is None else headless
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._captured = False

    def __enter__(self) -> BrowserSession:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # Most failures have already taken their own, better-timed picture.
        if exc is not None and not self._captured and not isinstance(exc, KeyboardInterrupt):
            self.capture_failure("unhandled-error")
        self.close()

    def start(self) -> None:
        for path in (self.config.session_dir, self.config.screenshot_dir):
            path.mkdir(parents=True, exist_ok=True)
        logger.info("Browser started (%s)", "hidden" if self.headless else "visible window")
        self._playwright = sync_playwright().start()
        try:
            self._context = self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(self.config.session_dir),
                headless=self.headless,
                accept_downloads=False,
                args=list(self.config.browser_args),
                viewport={"width": 1600, "height": 1000},
                locale="en-US",
            )
        except Exception as exc:  # pragma: no cover - environment specific
            self.close()
            raise NavigationError(
                f"Failed to launch Chromium: {exc}. On Linux run "
                "'uv run playwright install --with-deps chromium'."
            ) from exc

        self._context.set_default_timeout(self.config.browser_timeout_ms)
        self._context.set_default_navigation_timeout(self.config.browser_timeout_ms)
        self._closed = False
        # A person can close the window during --login.
        self._context.on("close", lambda _context: setattr(self, "_closed", True))
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()

    def close(self) -> None:
        """Close the context and stop the driver.  Never raises."""
        if self._context is not None:
            try:
                self._context.close()
            except Exception as exc:  # pragma: no cover - best effort
                logger.debug("Error closing browser context: %s", exc)
            finally:
                self._context = None
                self._page = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception as exc:  # pragma: no cover - best effort
                logger.debug("Error stopping Playwright: %s", exc)
            finally:
                self._playwright = None

    @property
    def is_open(self) -> bool:
        """False once the browser window was closed (e.g. by a person)."""
        return self._context is not None and not getattr(self, "_closed", False)

    @property
    def page(self) -> Page:
        if self._page is None:
            raise NavigationError("Browser session is not started")
        if self._page.is_closed() and self.is_open:
            # The tab was closed but the browser is still open: carry on in
            # another tab, or a new one.
            open_pages = [p for p in self.context.pages if not p.is_closed()]
            self._page = open_pages[-1] if open_pages else self.context.new_page()
        return self._page

    @property
    def context(self) -> BrowserContext:
        if self._context is None:
            raise NavigationError("Browser session is not started")
        return self._context

    def screenshot(self, label: str) -> Path | None:
        """Save a full-page screenshot.  Returns the path, or None on failure."""
        if self._page is None:
            return None
        safe = _SAFE_NAME.sub("-", label).strip("-") or "screenshot"
        path = self.config.screenshot_dir / f"{file_stamp()}_{safe}.png"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._page.screenshot(path=str(path), full_page=True)
            logger.debug("Saved screenshot %s", path)
            return path
        except Exception as exc:  # pragma: no cover - best effort
            logger.warning("Could not capture screenshot %s: %s", label, exc)
            return None

    def capture_failure(self, label: str) -> dict[str, str]:
        """Screenshot plus URL (query stripped) and title.  Page content is never dumped."""
        details: dict[str, str] = {}
        if self._page is None:
            return details
        try:
            details["url"] = safe_url(self._page.url)
            details["title"] = self._page.title()
        except Exception as exc:  # pragma: no cover - page may be dead
            logger.debug("Could not read page metadata: %s", exc)
        shot = self.screenshot(label)
        if shot is not None:
            details["screenshot"] = str(shot)
        if details:
            self._captured = True
            logger.debug("Browser failure context (%s): %s", label, details)
            logger.error("Picture of the page saved to %s", details.get("screenshot", "(failed)"))
        return details
