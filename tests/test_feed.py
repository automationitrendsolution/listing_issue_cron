"""The whole read, in a real Chromium, against a fake two-page list."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine, text

import run
from app import main as commands
from app.browser import BrowserSession
from app.database import IssueRepository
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
    lines = dict(commands.dry_run(settings))
    path = Path(lines["File"])
    with path.open(encoding="utf-8-sig", newline="") as handle:
        assert [r["asin"] for r in csv.DictReader(handle)] == ["A", "B", "C"]
    assert lines["Issues"] == "3 open (Product safety 2, Product condition 1)"
    assert "Not changed" in lines["Database"]
    assert "Product condition" in capsys.readouterr().out


def test_a_count_that_does_not_match_stops_after_one_retry(amazon, settings):
    amazon["ProductCondition"] = 2
    with pytest.raises(IncompleteDataError, match="Amazon says 2, read 1"):
        commands.dry_run(settings)
    assert amazon["loads"] == 2
    assert not list(settings.preview_dir.iterdir())


def test_a_full_run_saves_and_logs_the_result(amazon, settings, tmp_path, monkeypatch):
    for key in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD"):
        monkeypatch.setenv(key, "x")
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setattr(IssueRepository, "connect", lambda config: IssueRepository(engine))
    assert run.main([]) == 0
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM account_health_issues")).scalar() == 3
    engine.dispose()
    log = (settings.log_dir / "listing_issues.log").read_text(encoding="utf-8")
    assert "Step 3 of 3: Save to the database" in log
    assert "Database : Saved. 3 new, 0 already known, 0 resolved" in log
