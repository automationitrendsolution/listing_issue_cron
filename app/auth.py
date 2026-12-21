"""Seller Central sign-in.

The saved browser session does the real work: after one sign-in by a person
(``python run.py --login``) scheduled runs reuse it and never see a login form.

When the session has lapsed, :func:`sign_in` can fill in ``AMAZON_EMAIL`` /
``AMAZON_PASSWORD`` if they are configured.  It will not:

* read, solve, or submit a CAPTCHA;
* generate, guess or replay a two-step verification code;
* disguise the browser or defeat bot detection.

Any of those stops the run with :class:`AuthenticationError` (exit code 3),
and a person signs in again with ``--login``.  In ``--login`` a person is
present, so :func:`sign_in_interactive` may ask *them* for the two-step code.
"""

from __future__ import annotations

import getpass
from collections.abc import Callable

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from .browser import BrowserSession, safe_url
from .config import Settings
from .exceptions import AuthenticationError
from .logging_config import get_logger
from .selectors import Selectors

logger = get_logger("auth")

_SETTLE_MS = 15_000
#: Stop before Amazon locks the account for repeated wrong codes.
_MAX_OTP_ATTEMPTS = 3
#: Amazon's sign-in and challenge pages.
_SIGNIN_PATHS = ("/ap/signin", "/ap/mfa", "/ap/cvf", "/ap/challenge")
_CHALLENGE_PATHS = ("/ap/mfa", "/ap/cvf", "/ap/challenge")


def is_sign_in_url(url: str) -> bool:
    path = url.split("?", 1)[0].lower()
    return any(marker in path for marker in _SIGNIN_PATHS)


def _is_challenge_url(url: str) -> bool:
    path = url.split("?", 1)[0].lower()
    return any(marker in path for marker in _CHALLENGE_PATHS)


def is_showing_sign_in(session: BrowserSession, selectors: Selectors) -> bool:
    page = session.page
    return is_sign_in_url(page.url) or selectors.present(page, "sign_in_marker", timeout_ms=1_500)


def sign_in(session: BrowserSession, config: Settings, selectors: Selectors) -> None:
    """Unattended sign-in with the configured credentials.

    Raises:
        AuthenticationError: No credentials, credentials rejected, or Amazon
            asked for a CAPTCHA / two-step code.  Never retried.
    """
    if not config.can_auto_login:
        raise AuthenticationError(
            "The Seller Central session is missing or has expired. Sign in again by hand: "
            "uv run python run.py --login"
        )
    page = session.page
    logger.info("Amazon asks to sign in again; using the saved password for %s", _mask_email(config.amazon_email or ""))
    _assert_no_challenge(session, selectors, stage="before sign-in")
    _submit_credentials(session, page, selectors, config.amazon_email or "",
                        config.amazon_password or "")
    _assert_no_challenge(session, selectors, stage="after sign-in")
    logger.debug("Sign-in submitted; now at %s", safe_url(page.url))


def sign_in_interactive(
    session: BrowserSession,
    config: Settings,
    selectors: Selectors,
    *,
    prompt: Callable[[str], str] = input,
    secret_prompt: Callable[[str], str] = getpass.getpass,
    announce: Callable[[str], None] = print,
) -> None:
    """Sign in with a person at the keyboard (``--login`` on a server without a display).

    Email and password come from ``.env`` or are typed at the prompt; a
    two-step code is typed by the person from their own device.  An image
    CAPTCHA cannot be answered from a terminal and stops with a screenshot.
    """
    page = session.page
    if selectors.present(page, "signin_email_input", timeout_ms=3_000) or selectors.present(
        page, "signin_password_input", timeout_ms=1_000
    ):
        email = config.amazon_email or prompt("Seller Central email: ").strip()
        password = config.amazon_password or secret_prompt("Password (not shown, not stored): ")
        _submit_credentials(session, page, selectors, email, password)
    _answer_otp_if_asked(session, selectors, prompt=prompt, announce=announce)
    logger.debug("Interactive sign-in finished; now at %s", safe_url(page.url))


# -- helpers ------------------------------------------------------------------


def _submit_credentials(
    session: BrowserSession, page: Page, selectors: Selectors, email: str, password: str
) -> None:
    field = selectors.find(page, "signin_email_input", timeout_ms=5_000)
    if field is not None:
        # fill() sets the value through the DOM; the secret is never typed as
        # keystrokes into a trace or log.
        field.fill(email)
        _tick(page, selectors, "signin_remember_me")
        button = selectors.find(page, "signin_continue_button", timeout_ms=5_000)
        if button is not None:
            button.click()
            _settle(page)
            _assert_credentials_accepted(session, page, selectors)

    field = selectors.find(page, "signin_password_input", timeout_ms=10_000)
    if field is None:
        session.capture_failure("signin-password-field-missing")
        raise AuthenticationError(
            "Reached sign-in but the password field never appeared. Amazon may be asking "
            "for something only a person can supply. Run: uv run python run.py --login"
        )
    field.fill(password)
    _tick(page, selectors, "signin_remember_me")
    submit = selectors.find(page, "signin_submit_button", timeout_ms=5_000)
    if submit is None:
        session.capture_failure("signin-submit-missing")
        raise AuthenticationError("Could not find the sign-in button ('signin_submit_button').")
    submit.click()
    _settle(page)
    _assert_credentials_accepted(session, page, selectors)


def _answer_otp_if_asked(
    session: BrowserSession,
    selectors: Selectors,
    *,
    prompt: Callable[[str], str],
    announce: Callable[[str], None],
) -> None:
    page = session.page
    if selectors.present(page, "captcha_marker", timeout_ms=1_500):
        details = session.capture_failure("signin-captcha")
        raise AuthenticationError(
            "Amazon is showing an image CAPTCHA, which cannot be answered from a terminal "
            f"(screenshot: {details.get('screenshot', 'none')}). Run --login on a machine "
            "with a display. CAPTCHAs are deliberately not automated."
        )
    field = selectors.find(page, "otp_input", timeout_ms=4_000)
    if field is None:
        return

    announce("\n" + "=" * 72)
    announce("Amazon is asking for a two-step verification code.")
    announce("Enter it below. It is NOT stored or logged.")
    announce("=" * 72)
    for attempt in range(1, _MAX_OTP_ATTEMPTS + 1):
        try:
            raw = prompt(f"  Verification code (attempt {attempt}/{_MAX_OTP_ATTEMPTS}): ")
        except EOFError as exc:
            raise AuthenticationError(
                "No terminal input is available for the two-step code. Run --login from "
                "an interactive shell."
            ) from exc
        code = "".join(ch for ch in raw if ch.isdigit())
        if not code:
            continue
        field.fill(code)
        # "Don't require a code on this browser": this is what lets later
        # scheduled runs reuse the session without being asked again.
        _tick(page, selectors, "otp_remember_device")
        submit = selectors.find(page, "otp_submit_button", timeout_ms=4_000)
        if submit is None:
            session.capture_failure("otp-submit-missing")
            raise AuthenticationError("Two-step code box found but no submit button ('otp_submit_button').")
        submit.click()
        _settle(page)
        field = selectors.find(page, "otp_input", timeout_ms=3_000)
        if field is None:
            announce("  Code accepted.")
            return
        announce("  Amazon did not accept that code. Use the newest code you received.")

    session.capture_failure("otp-rejected")
    raise AuthenticationError(
        f"The two-step code was not accepted after {_MAX_OTP_ATTEMPTS} attempts. Stopping "
        "rather than risk locking the account."
    )


def _assert_credentials_accepted(session: BrowserSession, page: Page, selectors: Selectors) -> None:
    """Wrong credentials are never retried: repeating them locks the account."""
    banner = selectors.find(page, "signin_error_message", timeout_ms=2_000)
    if banner is None:
        return
    try:
        message = banner.inner_text(timeout=2_000).strip()
    except Exception:  # pragma: no cover - defensive
        message = "(could not read the error text)"
    session.capture_failure("signin-rejected")
    raise AuthenticationError(
        f"Amazon rejected the sign-in: {message[:300]} Check AMAZON_EMAIL / AMAZON_PASSWORD. "
        "Not retrying, to avoid locking the account."
    )


def _assert_no_challenge(session: BrowserSession, selectors: Selectors, *, stage: str) -> None:
    """The boundary this module will not cross: CAPTCHA and two-step codes."""
    if not _is_challenge_url(session.page.url) and not selectors.present(
        session.page, "security_challenge_marker", timeout_ms=2_000
    ):
        return
    session.capture_failure(f"security-challenge-{stage.replace(' ', '-')}")
    raise AuthenticationError(
        f"Amazon presented a security challenge (CAPTCHA / two-step code) {stage}. "
        "This is never answered automatically. Sign in once by hand with: "
        "uv run python run.py --login"
    )


def _tick(page: Page, selectors: Selectors, name: str) -> None:
    box = selectors.find(page, name, timeout_ms=1_500)
    if box is not None:
        try:
            box.check()
        except Exception as exc:  # pragma: no cover - cosmetic
            logger.debug("Could not tick %s: %s", name, exc)


def _settle(page: Page) -> None:
    for state in ("domcontentloaded", "networkidle"):
        try:
            page.wait_for_load_state(state, timeout=_SETTLE_MS)  # type: ignore[arg-type]
        except PlaywrightTimeoutError:
            logger.debug("Page did not reach %s within %d ms", state, _SETTLE_MS)


def _mask_email(email: str) -> str:
    """``someone@example.com`` -> ``s*****e@example.com``."""
    local, _, domain = email.partition("@")
    if not domain:
        return "***"
    if len(local) <= 2:
        return f"{local[:1]}***@{domain}"
    return f"{local[0]}{'*' * (len(local) - 2)}{local[-1]}@{domain}"
