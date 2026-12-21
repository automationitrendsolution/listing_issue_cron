"""Real Chromium against a fake Seller Central."""

from __future__ import annotations

import json

import pytest

from app import main as commands
from app.browser import BrowserSession
from app.exceptions import AuthenticationError, NavigationError

ISSUES = """<html><title>Account Health</title><body><h1>Product policies</h1>
<table><tr><th>Reason</th><th>ASIN</th></tr><tbody id=b></tbody></table>
<script>fetch('/api/issues?token=sekret&page=1').then(r => r.json()).then(d => {
  for (const i of d.issues) b.insertAdjacentHTML('beforeend',
    `<tr><td><a data-testid=ahd-reason-message-link>${i.reason}</a></td><td>${i.asin}</td></tr>`)})</script>
<kat-pagination id=ahd-pp-pagination-katal-control><i aria-label="Navigate forward"
 onclick="b.innerHTML='<tr><td><a data-testid=ahd-reason-message-link>Other</a></td><td>B0NEXT</td></tr>'">&gt;</i>
</kat-pagination></body></html>"""
SIGN_IN = "<html><title>Amazon Sign-In</title><form name=signIn><input id=ap_email name=email></form></html>"
PASSWORD = """<html><form name=signIn action=/ap/done><input id=ap_email name=email>
<input id=ap_password name=password type=password><input id=signInSubmit type=submit></form></html>"""
OTP = "<html><form><input id=auth-mfa-otpcode name=otpCode></form></html>"
PICKER = """<html><h1>Select an account</h1><div onclick="go.disabled=false">United States</div>
<div>Canada</div><button id=go disabled onclick="location='/picked'">Select account</button></html>"""
ISSUES_PATH = "/performance/account/health/product-policies"


@pytest.fixture
def amazon(monkeypatch):
    """Answers every request; ``pages`` maps a path to HTML or a redirect."""
    pages = {ISSUES_PATH: ISSUES}
    start = BrowserSession.start

    def answer(route, request):
        path = request.url.split("?")[0].split("amazon.com", 1)[-1]
        if path == "/api/issues":
            return route.fulfill(json={"csrfToken": "sekret",
                                       "issues": [{"reason": "Safety", "asin": "B0TEST"}]})
        if path in ("/ap/done", "/picked"):
            pages[ISSUES_PATH] = pages.get("after", ISSUES)
        body = pages.get(path, "<html>ok</html>")
        if body.startswith("/"):
            # Not a 302: Playwright does not intercept the target of one.
            body = f"<script>location.replace('{body}')</script>"
        return route.fulfill(body=body, content_type="text/html")

    def patched(self):
        start(self)
        self.context.route("**/*", answer)

    monkeypatch.setattr(BrowserSession, "start", patched)
    return pages


def _with_password(monkeypatch):
    from app.config import load_settings
    monkeypatch.setenv("AMAZON_EMAIL", "a@example.com")
    monkeypatch.setenv("AMAZON_PASSWORD", "hunter2")
    return load_settings()


def _session_log(settings):
    return (settings.log_dir / commands.SESSION_LOG).read_text(encoding="utf-8")


def test_inspect_saves_rows_and_background_data(amazon, settings):
    folder = commands.inspect_page(settings)
    structure = json.loads((folder / "structure.json").read_text(encoding="utf-8"))
    assert structure["settled"]
    assert [c["text"] for c in structure["frames"][0]["rows"][1]["cells"]] == ["Safety", "B0TEST"]
    index = json.loads((folder / "responses.json").read_text(encoding="utf-8"))
    assert index[0]["query_names"] == ["token", "page"]
    assert json.loads((folder / "response-01.json").read_text())["issues"][0]["asin"] == "B0TEST"
    assert "B0TEST" in (folder / "rows-page-1.html").read_text(encoding="utf-8")
    assert "B0NEXT" in (folder / "rows-page-2.html").read_text(encoding="utf-8")
    assert (folder / "page.png").stat().st_size > 0
    assert not any("sekret" in p.read_text(encoding="utf-8") for p in folder.glob("*.json"))


def test_unfinished_and_non_json_responses_do_not_block(tmp_path):
    """An open event stream never fires requestfinished, so it is never read."""
    from types import SimpleNamespace as NS

    from app.inspector import ResponseRecorder

    handlers = {}
    recorder = ResponseRecorder(NS(on=lambda name, fn: handlers.update({name: fn})))
    assert list(handlers) == ["requestfinished"]

    def not_json():
        raise ValueError("not JSON")

    handlers["requestfinished"](NS(
        url="https://sellercentral.amazon.com/page", resource_type="fetch", method="GET",
        response=lambda: NS(status=200, headers={"content-type": "text/html"}, json=not_json)))
    assert recorder.save(tmp_path) == 0
    entry = json.loads((tmp_path / "responses.json").read_text(encoding="utf-8"))[0]
    assert entry["content_type"] == "text/html" and "not JSON" in entry["skipped"]


def test_valid_session_is_reported(amazon, settings):
    assert "still valid" in commands.check_session(settings)
    assert "OK" in _session_log(settings)


def test_lapsed_session_without_password_needs_a_person(amazon, settings):
    amazon[ISSUES_PATH] = SIGN_IN
    with pytest.raises(AuthenticationError):
        commands.check_session(settings)
    assert "FAILED | AuthenticationError" in _session_log(settings)


def test_lapsed_session_recovers_with_password(amazon, monkeypatch):
    amazon[ISSUES_PATH] = PASSWORD
    settings = _with_password(monkeypatch)
    settings.ensure_directories()
    assert "password was enough" in commands.check_session(settings)


def test_two_step_code_stops_the_run(amazon, monkeypatch):
    amazon[ISSUES_PATH] = PASSWORD
    amazon["/ap/done"] = "/ap/mfa"
    amazon["/ap/mfa"] = OTP
    settings = _with_password(monkeypatch)
    settings.ensure_directories()
    with pytest.raises(AuthenticationError, match="security challenge"):
        commands.check_session(settings)


def test_account_picker_is_answered(amazon, settings):
    amazon[ISSUES_PATH] = PICKER
    assert "OK" in commands.check_session(settings)


def test_redirect_to_another_page_is_an_error(amazon, settings):
    amazon[ISSUES_PATH] = "/home"
    with pytest.raises(NavigationError, match="Account Health"):
        commands.check_session(settings)


def test_login_records_the_time(amazon, settings, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "")
    commands.login(settings, headed=False)
    assert (settings.state_dir / commands.LAST_LOGIN_FILE).is_file()
    assert "0h 00m" in commands.check_session(settings)
