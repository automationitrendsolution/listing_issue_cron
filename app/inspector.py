"""Records what the issues page is made of, so the scraper is built on facts.

Saves to ``data/inspect/<time>/``:

* ``page.png``       what the page looked like
* ``structure.json`` tables, rows, paging controls, headings (per frame)
* ``rows-page-N.html`` the markup of each issue row, for pages 1 and 2
* ``responses.json`` everything the page fetched in the background
* ``response-NN.json`` the content of those that were JSON

The only thing it clicks is the list's "next page" arrow, once.

The files hold real account data and stay on this computer (git-ignored).
In the JSON files, values under credential-like keys are masked and URL query
values are dropped.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from playwright.sync_api import Error as PlaywrightError, Page, Request

from .browser import safe_url
from .logging_config import get_logger
from .selectors import Selectors
from .timeutils import file_stamp

logger = get_logger("inspector")

#: How long the list may take to appear, and how long it must stay unchanged.
LOAD_TIMEOUT_SECONDS = 45
STABLE_SECONDS = 4
#: How long the next page of the list may take to appear.
PAGE_CHANGE_SECONDS = 30

_SECRET_KEY = re.compile(
    r"token|csrf|secret|password|cookie|credential|session_?id|authorization|e-?mail|phone",
    re.IGNORECASE,
)


def redact(value: Any) -> Any:
    """A copy of a JSON value with credential-like fields masked."""
    if isinstance(value, dict):
        return {k: "***" if _SECRET_KEY.search(str(k)) and v else redact(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


class ResponseRecorder:
    """Keeps the background requests Seller Central makes for the page.

    Only requests that *finished* are kept: reading the body of one that is
    still open (a live event stream) waits forever.
    """

    def __init__(self, page: Page) -> None:
        self._requests: list[Request] = []
        page.on("requestfinished", self._on_finished)

    def _on_finished(self, request: Request) -> None:
        # Bodies are read later: reading inside the event handler can deadlock.
        host = urlsplit(request.url).hostname or ""
        if host.startswith("sellercentral.amazon.") and request.resource_type in ("xhr", "fetch"):
            self._requests.append(request)

    def save(self, folder: Path) -> int:
        index: list[dict[str, Any]] = []
        saved = 0
        for request in list(self._requests):
            entry: dict[str, Any] = {
                "method": request.method,
                "url": safe_url(request.url),
                "query_names": [k for k, _ in parse_qsl(urlsplit(request.url).query,
                                                        keep_blank_values=True)],
            }
            index.append(entry)
            try:
                response = request.response()
                if response is None:
                    entry["skipped"] = "no response"
                    continue
                entry["status"] = response.status
                entry["content_type"] = response.headers.get("content-type", "")
                body = response.json()
            except (PlaywrightError, ValueError) as exc:
                entry["skipped"] = f"{type(exc).__name__}: {str(exc)[:120]}"
                continue
            saved += 1
            entry["file"] = f"response-{saved:02d}.json"
            _write_json(folder / entry["file"], redact(body))
        _write_json(folder / "responses.json", index)
        return saved


def inspect(page: Page, recorder: ResponseRecorder, selectors: Selectors, root: Path) -> Path:
    """Wait for the page to finish loading, then save everything about it."""
    settled = wait_until_stable(page)
    if not settled:
        logger.warning("The page was still changing after %ds; saving it as it is",
                       LOAD_TIMEOUT_SECONDS)
    folder = root / file_stamp()
    folder.mkdir(parents=True)

    page.screenshot(path=str(folder / "page.png"), full_page=True)
    frames = []
    for frame in page.frames:
        try:
            frames.append({"url": safe_url(frame.url), **frame.evaluate(_STRUCTURE_JS)})
        except PlaywrightError as exc:
            logger.debug("Could not read a frame: %s", exc)
    _write_json(folder / "structure.json",
                {"title": page.title(), "settled": settled, "frames": frames})
    first = _save_rows(page, folder, 1)
    if first and _go_to_next_page(page, selectors, first):
        _save_rows(page, folder, 2)
        page.screenshot(path=str(folder / "page-2.png"), full_page=True)
    count = recorder.save(folder)
    logger.info("Saved the page structure and %d background response(s) to %s", count, folder)
    return folder


def _save_rows(page: Page, folder: Path, number: int) -> list[str]:
    rows: list[str] = page.evaluate(_ROWS_JS)
    (folder / f"rows-page-{number}.html").write_text("\n<!-- row -->\n".join(rows),
                                                     encoding="utf-8")
    logger.info("Page %d of the list shows %d issue(s)", number, len(rows))
    return rows


def _go_to_next_page(page: Page, selectors: Selectors, current: list[str]) -> bool:
    arrow = selectors.find(page, "next_page", timeout_ms=2_000)
    if arrow is None:
        logger.info("No next-page arrow")
        return False
    arrow.click()
    for _ in range(PAGE_CHANGE_SECONDS):
        page.wait_for_timeout(1_000)
        rows = page.evaluate(_ROWS_JS)
        if rows and rows[0] != current[0]:
            wait_until_stable(page)
            return True
    logger.warning("Clicked the next-page arrow but the list did not change")
    return False


def wait_until_stable(page: Page) -> bool:
    previous, unchanged = -1, 0
    for _ in range(LOAD_TIMEOUT_SECONDS):
        try:
            size = page.evaluate(_SIZE_JS)
        except PlaywrightError:
            size = -1  # navigating
        unchanged = unchanged + 1 if size == previous and size > 0 else 0
        if unchanged >= STABLE_SECONDS:
            return True
        previous = size
        page.wait_for_timeout(1_000)
    return False


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")


#: Markup of each issue row: from its reason link, up to the largest element
#: that still holds only that one link.
_ROWS_JS = r"""
() => Array.from(document.querySelectorAll('[data-testid="ahd-reason-message-link"]')).map(link => {
  let row = link;
  while (row.parentElement && row.parentElement.querySelectorAll(
      '[data-testid="ahd-reason-message-link"]').length === 1) row = row.parentElement;
  return row.outerHTML;
})
"""

#: Total elements on the page, shadow roots included.
_SIZE_JS = r"""
() => {
  let n = 0;
  const walk = root => {
    for (const el of root.querySelectorAll('*')) { n++; if (el.shadowRoot) walk(el.shadowRoot); }
  };
  walk(document);
  return n;
}
"""

#: Headings, controls and table rows, descending into open shadow roots
#: (Seller Central's "kat-*" components).
_STRUCTURE_JS = r"""
() => {
  const controls = [], rows = [];
  const clean = (s, n) => (s || '').trim().replace(/\s+/g, ' ').slice(0, n) || undefined;
  const isRow = el => /^(tr|kat-table-row)$/i.test(el.tagName) || el.getAttribute('role') === 'row';
  const wanted = /^(button|a|input|select|option|label|kat-[a-z-]+|h[1-4]|table)$/i;
  const walk = (root, depth) => {
    for (const el of root.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        const attrs = {};
        for (const a of el.getAttributeNames())
          if (/^(id|class|role|aria-label|label|name|type|page|total-items|items-per-page|data-test.*)$/.test(a))
            attrs[a] = (el.getAttribute(a) || '').slice(0, 120);
        const tag = el.tagName.toLowerCase();
        if (isRow(el))
          rows.push({tag, depth, attrs, cells: Array.from(el.children).slice(0, 30).map(
            c => ({tag: c.tagName.toLowerCase(), text: clean(c.innerText, 300)}))});
        else if (wanted.test(tag) || el.getAttribute('role'))
          controls.push({tag, depth, attrs, text: clean(el.innerText, 120)});
      }
      if (el.shadowRoot) walk(el.shadowRoot, depth + 1);
    }
  };
  walk(document, 0);
  return {row_count: rows.length, rows: rows.slice(0, 60), controls: controls.slice(0, 1500),
          text: clean(document.body && document.body.innerText, 20000)};
}
"""
