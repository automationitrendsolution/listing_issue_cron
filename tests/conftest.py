"""Tests never reach Amazon: every request is answered by a local fake."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings, load_settings

_KEYS = ("ISSUES_URL", "ACCOUNT_MARKETPLACE", "AMAZON_EMAIL", "AMAZON_PASSWORD",
         "AMAZON_AUTO_LOGIN", "SELECTORS_FILE", "HEADLESS", "BROWSER_TIMEOUT_MS", "BROWSER_ARGS",
         "BROWSER_NO_SANDBOX", "LOG_LEVEL", "LOG_RETENTION_DAYS",
         "DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_TABLE", "DB_SSL_CA",
         "DB_SSL_DISABLED", "DB_SSL_VERIFY_CERT", "DB_CONNECT_TIMEOUT_SECONDS")


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("app.config.load_dotenv", lambda *_a, **_k: False)
    for key in _KEYS:
        monkeypatch.delenv(key, raising=False)
    # No name resolves, so anything the fake does not answer fails instead of
    # reaching the real site.
    monkeypatch.setenv("BROWSER_ARGS", "--host-resolver-rules=MAP * ~NOTFOUND")
    for name in ("SESSION", "SCREENSHOT", "INSPECT", "PREVIEW", "STATE", "LOG"):
        monkeypatch.setenv(f"{name}_DIR", str(tmp_path / name.lower()))


@pytest.fixture
def settings() -> Settings:
    loaded = load_settings()
    loaded.ensure_directories()
    return loaded


def make_violation(asin: str = "B0TEST", category: str = "ProductSafety", **changes) -> dict:
    """An issue shaped like the live feed on 2026-12-21, with made-up values."""
    violation = {
        "violationId": f"SELLER_ATVPDKIKX0DER_{asin}_hash=_1", "metricName": category,
        "status": "Open", "ahrImpact": "No impact", "gmsImpact": "$47,378", "subReason": None,
        "impactDate": {"formattedDate": "Aug 19, 2026", "timestamp": 20684},
        "dueDate": {"formattedDate": "Dec 22, 2026", "timestamp": 20809},
        "affectedEntity": {"asins": [asin], "skus": ["SKU1", "SKU2"], "title": "Fan \u2013 White"},
        "actionTaken": {"text": "Listing at risk of removal", "isRemoved": False},
        "listingProtection": {"status": "GRACE_PERIOD"},
        "reason": {"reason": "Lithium Battery: Safety", "policyUrl": "/help/x"},
        "nextSteps": {"buttonText": "Under review",
                      "statusText": "Status: Your submission is under review."},
        "priorityActionInfo": {"daysRemaining": 1, "pastDueDate": False},
        "viewDetails": {"contentList": ["Provide documents."]},
        "issueList": [{"issueType": "COSS.PRODUCT_SAFETY", "parameters": {
            "policy_name": "ps_x", "documentSubmissionTimestamp": "1788378213612",
            "future_enforcements": '[{"action":"inventory_removal","scheduledAt":1800561147},'
                                   '{"action":"website_rejected","scheduledAt":1797969147}]'}}],
    }
    return {**violation, **changes}
