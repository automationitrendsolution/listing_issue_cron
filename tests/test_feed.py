"""The whole read, in a real Chromium, against a fake two-page list."""

from __future__ import annotations

import csv
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from app import main as commands
from app.browser import BrowserSession
from app.exceptions import IncompleteDataError
from tests.conftest import make_violation

PAGE = """<html><body><div id=n></div><kat-pagination id=ahd-pp-pagination-katal-control>
<i aria-label="Navigate forward" onclick="load(next)">&gt;</i></kat-pagination><script>
let next = '';
const load = t => fetch('/ahd/violations?metricNames=ProductSafety,ProductCondition&nextPageToken='
  + encodeURIComponent(t)).then(r => r.json()).then(d => { next = d.nextPageToken; n.innerText = t; });
fetch('/ahd/summary?platform=x'); load('');
</script></body></html>"""


@pytest.fixture
def amazon(monkeypatch):
    state = {"ProductSafety": 2, "ProductCondition": 1, "loads": 0}
    pages = {"": ([make_violation("A"), make_violation("B")], "t+1="),
             "t+1=": ([make_violation("C", "ProductCondition")], None)}

    def answer(route, request):
        parts = urlsplit(request.url)
        if parts.path == "/ahd/summary":
            metrics = {k: {"defects": {"count": state[k]}}
                       for k in ("ProductSafety", "ProductCondition")}
            return route.fulfill(body=json.dumps({"listingLevelMetrics": metrics}))
        if parts.path == "/ahd/violations":
            token = parse_qs(parts.query, keep_blank_values=True)["nextPageToken"][0]
            violations, following = pages[token]
            return route.fulfill(body=json.dumps({
                "violations": violations, "nextPageToken": following,
                "marketplaceId": "ATVPDKIKX0DER", "startDate": "2026-06-25"}))
        state["loads"] += 1
        return route.fulfill(body=PAGE, content_type="text/html")

    start = BrowserSession.start
    monkeypatch.setattr(BrowserSession, "start",
                        lambda self: (start(self), self.context.route("**/*", answer)))
    return state


def test_dry_run_reads_every_page(amazon, settings, capsys):
    path = commands.dry_run(settings)
    with path.open(encoding="utf-8-sig", newline="") as handle:
        assert [r["asin"] for r in csv.DictReader(handle)] == ["A", "B", "C"]
    assert "3 open issue(s), nothing was saved" in capsys.readouterr().out


def test_a_count_that_does_not_match_stops_after_one_retry(amazon, settings):
    amazon["ProductCondition"] = 2
    with pytest.raises(IncompleteDataError, match="Amazon says 2, read 1"):
        commands.dry_run(settings)
    assert amazon["loads"] == 2
    assert not list(settings.preview_dir.iterdir())
