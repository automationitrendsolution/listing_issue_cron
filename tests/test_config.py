from __future__ import annotations

import pytest

import run
from app.config import load_database_config, load_settings
from app.exceptions import ConfigurationError
from app.inspector import redact


def test_defaults_point_at_the_requested_page(settings):
    assert settings.issues_path == "/performance/account/health/product-policies"
    assert "t=" not in settings.issues_url  # every category
    assert not settings.can_auto_login


@pytest.mark.parametrize("url", [
    "http://sellercentral.amazon.com/x",
    "https://sellercentral.example.com/x",
    "https://evil.com/sellercentral.amazon.com",
])
def test_only_seller_central_is_accepted(monkeypatch, url):
    monkeypatch.setenv("ISSUES_URL", url)
    with pytest.raises(ConfigurationError):
        load_settings()


def test_email_without_password_is_rejected(monkeypatch):
    monkeypatch.setenv("AMAZON_EMAIL", "a@example.com")
    with pytest.raises(ConfigurationError):
        load_settings()


def test_password_is_not_in_repr(monkeypatch):
    monkeypatch.setenv("AMAZON_EMAIL", "a@example.com")
    monkeypatch.setenv("AMAZON_PASSWORD", "hunter2")
    assert "hunter2" not in repr(load_settings())


def test_redact_masks_nested_credentials_and_keeps_issue_fields():
    body = {"asin": "B0TEST", "csrfToken": "x", "rows": [{"sku": "A", "contactEmail": "a@b.c"}]}
    assert redact(body) == {"asin": "B0TEST", "csrfToken": "***",
                            "rows": [{"sku": "A", "contactEmail": "***"}]}


def test_database_settings_are_needed_only_to_save(settings):
    with pytest.raises(ConfigurationError, match="DB_HOST"):
        load_database_config()


@pytest.mark.parametrize("table", ["x; DROP TABLE y", "a b", "a`b"])
def test_odd_table_names_are_rejected(monkeypatch, table):
    for key in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD"):
        monkeypatch.setenv(key, "x")
    monkeypatch.setenv("DB_TABLE", table)
    with pytest.raises(ConfigurationError, match="DB_TABLE"):
        load_database_config()


def test_modes_cannot_be_combined():
    with pytest.raises(SystemExit):
        run.main(["--login", "--dry-run"])
