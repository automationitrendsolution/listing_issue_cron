"""Seller Central's "Select an account" page.

Carried over from the order-report cron, where it runs against the live site.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError, Locator, Page

from .browser import BrowserSession, safe_url
from .exceptions import AuthenticationError, NavigationError
from .logging_config import get_logger
from .selectors import Selectors
from .timeutils import file_stamp

logger = get_logger("account-picker")

#: Collapsed groups opened at most, wheel scrolls tried, and how long Seller
#: Central may take to leave the picker after confirming.
PICKER_MAX_GROUPS = 10
PICKER_MAX_SCROLLS = 15
PICKER_LEAVE_SECONDS = 60


def _text(item: Locator) -> str:
    try:
        return item.inner_text(timeout=2_000)
    except PlaywrightError:
        return ""


class AccountPicker:
    """Seller Central's "Select an account" page (unified, multi-marketplace accounts).

    Picks exactly ``ACCOUNT_MARKETPLACE`` (default "United States") and
    confirms.  It never falls back to another account or marketplace: when
    the marketplace is missing or appears more than once, it stops with a
    clear error and a person chooses during ``--login``.

    Each time the picker shows, a screenshot and a snapshot of the page's
    structure (tags, roles, ARIA state, short visible text) are saved to
    ``SCREENSHOT_DIR`` so the selectors can be checked against the real page.
    """

    def __init__(self, session: BrowserSession, selectors: Selectors, marketplace: str) -> None:
        self.session = session
        self.sel = selectors
        self.marketplace = marketplace

    @property
    def page(self) -> Page:
        return self.session.page

    def is_showing(self, timeout_ms: int = 1_500) -> bool:
        return self.sel.present(self.page, "account_picker_marker", timeout_ms=timeout_ms)

    def choose(self) -> None:
        """Select the marketplace and confirm.

        Raises:
            AuthenticationError: The marketplace is not in the list, or is in
                it more than once.  Nothing was selected; a person decides.
            NavigationError: The confirm button was missing or disabled, or
                Seller Central stayed on the picker.
        """
        logger.info("Seller Central is asking which account to use; choosing %r", self.marketplace)
        self.snapshot()
        option = self._find_option()
        if option is None:
            self.session.capture_failure("account-picker-marketplace-missing")
            raise AuthenticationError(
                f"'{self.marketplace}' is not in Seller Central's account list, so no account "
                "was selected (ACCOUNT_MARKETPLACE in .env). Choose it by hand during: "
                "uv run python run.py --login"
            )
        option.click()
        logger.info("Selected %r in the account list", self.marketplace)

        confirm = self.sel.find(self.page, "account_picker_confirm", timeout_ms=10_000)
        if confirm is None:
            self.session.capture_failure("account-picker-confirm-missing")
            raise NavigationError(
                "Selected the marketplace but found no 'Select account' button "
                "('account_picker_confirm' in config/selectors.json)."
            )
        if not self._wait_enabled(confirm, seconds=10):
            self.session.capture_failure("account-picker-confirm-disabled")
            raise NavigationError(
                f"'Select account' stayed disabled after choosing '{self.marketplace}'; the "
                "click may not have selected it ('account_picker_option')."
            )
        confirm.click()
        logger.info("Clicked 'Select account'; waiting for Seller Central to load")
        if not self._wait_until_left(PICKER_LEAVE_SECONDS):
            self.session.capture_failure("account-picker-still-showing")
            raise NavigationError(
                f"Seller Central still shows 'Select an account' {PICKER_LEAVE_SECONDS}s after "
                "confirming."
            )
        logger.info("Account %r selected", self.marketplace)

    def snapshot(self) -> Path | None:
        """Screenshot + structure snapshot of the picker, for checking selectors.

        Holds account and marketplace names only -- this page shows no orders
        or buyer data.
        """
        shot = self.session.screenshot("account-picker")
        try:
            structure = self.page.evaluate(_PICKER_JS)
            out = self.session.config.screenshot_dir / f"{file_stamp()}_account-picker.json"
            out.write_text(json.dumps({"url": safe_url(self.page.url),
                                       "title": self.page.title(),
                                       "elements": structure}, indent=2), encoding="utf-8")
            logger.info("Saved account picker structure %s", out)
        except Exception as exc:  # noqa: BLE001 - diagnostics must never stop the run
            logger.warning("Could not save the account picker structure: %s", exc)
        return shot

    # -- helpers -------------------------------------------------------------

    def _options(self) -> list[Locator]:
        """Every element on the page whose text is exactly the marketplace."""
        for selector in self.sel.candidates("account_picker_option", label=self.marketplace):
            try:
                items = self.page.locator(selector).all()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Selector %r for account_picker_option raised %s", selector, exc)
                continue
            exact = [item for item in items if _text(item).strip() == self.marketplace]
            if exact:
                return exact
        return []

    def _find_option(self) -> Locator | None:
        """Scroll, search, then expand collapsed groups until the marketplace shows.

        The live page (screenshot 2026-10-16) lists the marketplaces of an
        already-open account group alphabetically in a scrolling box, so
        "United States" starts below the fold.  Scrolling comes first; the
        Search box is the fallback; collapsed groups are opened last, so
        nothing else on the page is clicked unless it has to be.
        """
        option = self._visible_option()
        if option is not None:
            return option
        for _ in range(PICKER_MAX_SCROLLS):
            if not self.page.evaluate(_SCROLL_LISTS_JS):
                break  # every scrolling box is at its end
            self.page.wait_for_timeout(300)
            option = self._visible_option()
            if option is not None:
                return option
        search = self.sel.find(self.page, "account_picker_search", timeout_ms=1_000)
        if search is not None:
            logger.info("Searching the account list for %r", self.marketplace)
            search.fill(self.marketplace)
            search.press("Enter")
            self.page.wait_for_timeout(1_000)
            option = self._visible_option()
            if option is not None:
                return option
        for _ in range(PICKER_MAX_GROUPS):
            toggle = self.sel.find(self.page, "account_picker_group_toggle", timeout_ms=1_000)
            if toggle is None:
                break
            logger.info("Expanding account group %r", _text(toggle).strip()[:60])
            toggle.click()
            self.page.wait_for_timeout(500)
            option = self._visible_option()
            if option is not None:
                return option
        return None

    def _visible_option(self) -> Locator | None:
        """The marketplace, scrolled into view -- or None if not shown yet.

        Raises:
            AuthenticationError: It is listed more than once (several accounts):
                not ours to guess.
        """
        options = self._options()
        if len(options) > 1:
            self.session.capture_failure("account-picker-ambiguous")
            raise AuthenticationError(
                f"'{self.marketplace}' appears {len(options)} times in the account list "
                "(several accounts?), so none was selected. Choose by hand during: "
                "uv run python run.py --login"
            )
        # Displayed (even if scrolled out of the box's view): bring it into
        # view.  Not displayed: it is inside a collapsed group.
        if options and options[0].is_visible():
            options[0].scroll_into_view_if_needed(timeout=5_000)
            return options[0]
        return None

    @staticmethod
    def _wait_enabled(locator: Locator, *, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                if locator.is_enabled() and locator.get_attribute("disabled") is None:
                    return True
            except PlaywrightError:
                pass
            time.sleep(0.25)
        return False

    def _wait_until_left(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                self.page.wait_for_load_state("domcontentloaded", timeout=5_000)
            except PlaywrightError:
                pass
            if not self.is_showing(timeout_ms=500):
                return True
            self.page.wait_for_timeout(1_000)
        return False


#: Scrolls every scrolling box on the page (the account list is one) down by
#: most of its height.  True while at least one of them moved.
_SCROLL_LISTS_JS = r"""
() => {
  let moved = false;
  const walk = root => {
    for (const el of root.querySelectorAll('*')) {
      const cs = getComputedStyle(el);
      if (/(auto|scroll)/.test(cs.overflowY) && el.scrollHeight > el.clientHeight + 1) {
        const before = el.scrollTop;
        el.scrollTop = before + Math.max(40, el.clientHeight * 0.8);
        el.dispatchEvent(new Event('scroll', {bubbles: true}));
        if (el.scrollTop !== before) moved = true;
      }
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  return moved;
}
"""

#: Structure of the account picker: every visible element that has its own
#: text, a role, ARIA state, or can be clicked or scrolled -- so the picker's
#: real markup (plain divs included) can be matched to selectors.
_PICKER_JS = r"""
() => {
  const out = [];
  const own = el => Array.from(el.childNodes).filter(n => n.nodeType === 3)
    .map(n => n.textContent).join(' ').trim().replace(/\s+/g, ' ').slice(0, 60);
  const walk = (root, depth) => {
    for (const el of root.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const scrollable = /(auto|scroll)/.test(cs.overflowY) && el.scrollHeight > el.clientHeight;
      const text = own(el);
      const attrs = {};
      for (const a of el.getAttributeNames()) {
        if (/^(role|aria-.*|data-test.*|data-testid|type|name|label|value|disabled|tabindex|checked|selected)$/.test(a))
          attrs[a] = (el.getAttribute(a) || '').slice(0, 60);
      }
      const clickable = cs.cursor === 'pointer' || /^(button|a|input|label|kat-.*)$/i.test(el.tagName);
      const visible = r.width > 0 && r.height > 0 && cs.visibility !== 'hidden';
      if ((text || Object.keys(attrs).length || clickable || scrollable) && (visible || scrollable)) {
        out.push({
          tag: el.tagName.toLowerCase(), depth,
          id: el.id || undefined,
          classes: (typeof el.className === 'string' ? el.className : '').split(/\s+/).filter(Boolean).slice(0, 4),
          attrs, text: text || undefined, clickable, scrollable: scrollable || undefined,
          visible, box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
        });
      }
      if (el.shadowRoot) walk(el.shadowRoot, depth + 1);
    }
  };
  walk(document, 0);
  return out.slice(0, 2500);
}
"""

