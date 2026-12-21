"""Configuration, read from the environment and ``.env``.

Exported variables win over ``.env``.  The database settings are only required
when a run saves; signing in, inspecting and ``--dry-run`` work without them.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote_plus, urlsplit

from dotenv import load_dotenv

from .exceptions import ConfigurationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_ISSUES_URL = (
    "https://sellercentral.amazon.com/performance/account/health/product-policies"
    "?sortField=CREATION_DATE&sortByOrder=DESC"
)

DEFAULT_TABLE = "account_health_issues"

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}
_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def _get(name: str, default: str | None = None) -> str | None:
    value = (os.environ.get(name) or "").strip()
    return value or default


def _get_bool(name: str, default: bool) -> bool:
    raw = _get(name)
    if raw is None:
        return default
    if raw.lower() in _TRUE_VALUES:
        return True
    if raw.lower() in _FALSE_VALUES:
        return False
    raise ConfigurationError(f"{name} must be true or false, got {raw!r}")


def _get_int(name: str, default: int, *, minimum: int) -> int:
    raw = _get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a whole number, got {raw!r}") from exc
    if value < minimum:
        raise ConfigurationError(f"{name} must be at least {minimum}, got {value}")
    return value


def _get_path(name: str, default: str) -> Path:
    path = Path(_get(name, default) or default).expanduser()
    return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _browser_args() -> tuple[str, ...]:
    # The default /dev/shm on small servers is too small and Chromium crashes.
    args = ["--disable-dev-shm-usage"]
    args.extend(p.strip() for p in (_get("BROWSER_ARGS") or "").split(",") if p.strip())
    if _get_bool("BROWSER_NO_SANDBOX", False):
        args.append("--no-sandbox")
    return tuple(dict.fromkeys(args))


@dataclass(frozen=True)
class DatabaseConfig:
    host: str
    port: int
    name: str
    user: str
    password: str = field(repr=False)
    table: str
    connect_timeout_seconds: int
    ssl_ca: Path | None
    ssl_verify_cert: bool
    ssl_disabled: bool

    def connect_args(self) -> dict[str, object]:
        args: dict[str, object] = {"connection_timeout": self.connect_timeout_seconds}
        if self.ssl_disabled:
            args["ssl_disabled"] = True
        elif self.ssl_ca is not None:
            args["ssl_ca"] = str(self.ssl_ca)
            args["ssl_verify_cert"] = self.ssl_verify_cert
        return args

    @property
    def url(self) -> str:
        """SQLAlchemy URL.  Holds the password: never log it."""
        return (f"mysql+mysqlconnector://{quote_plus(self.user)}:{quote_plus(self.password)}"
                f"@{self.host}:{self.port}/{self.name}")


def load_database_config() -> DatabaseConfig:
    """The MySQL settings.  Call after :func:`load_settings` has read ``.env``."""
    values = {name: _get(name) for name in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD")}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigurationError(f"Set {', '.join(missing)} in .env to save to the database.")
    table = _get("DB_TABLE", DEFAULT_TABLE) or DEFAULT_TABLE
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", table):
        raise ConfigurationError(f"DB_TABLE must be a plain table name, got {table!r}")
    return DatabaseConfig(
        host=values["DB_HOST"] or "",
        port=_get_int("DB_PORT", 3306, minimum=1),
        name=values["DB_NAME"] or "",
        user=values["DB_USER"] or "",
        password=values["DB_PASSWORD"] or "",
        table=table,
        connect_timeout_seconds=_get_int("DB_CONNECT_TIMEOUT_SECONDS", 30, minimum=1),
        ssl_ca=_get_path("DB_SSL_CA", "") if _get("DB_SSL_CA") else None,
        ssl_verify_cert=_get_bool("DB_SSL_VERIFY_CERT", False),
        ssl_disabled=_get_bool("DB_SSL_DISABLED", False),
    )


@dataclass(frozen=True)
class Settings:
    """Validated runtime configuration."""

    issues_url: str
    #: On "Select an account", the only marketplace that is ever chosen.
    account_marketplace: str

    #: Optional: fills the sign-in form when the saved session has lapsed.
    #: Two-step codes and CAPTCHAs are never answered automatically.
    amazon_email: str | None
    amazon_password: str | None = field(repr=False)
    auto_login: bool

    session_dir: Path
    screenshot_dir: Path
    inspect_dir: Path
    preview_dir: Path
    state_dir: Path
    log_dir: Path
    selectors_file: Path

    headless: bool
    browser_timeout_ms: int
    browser_args: tuple[str, ...]

    log_level: str
    log_retention_days: int

    @property
    def lock_file(self) -> Path:
        return self.state_dir / "listing_issues.lock"

    @property
    def issues_path(self) -> str:
        return urlsplit(self.issues_url).path

    @property
    def can_auto_login(self) -> bool:
        return self.auto_login and bool(self.amazon_email and self.amazon_password)

    def ensure_directories(self) -> None:
        for path in (self.session_dir, self.screenshot_dir, self.inspect_dir, self.preview_dir,
                     self.state_dir, self.log_dir):
            path.mkdir(parents=True, exist_ok=True)


def load_settings(env_file: Path | None = None) -> Settings:
    """Read, validate and return the configuration."""
    load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)

    url = _get("ISSUES_URL", DEFAULT_ISSUES_URL) or DEFAULT_ISSUES_URL
    parts = urlsplit(url)
    # The password may be typed into whatever this opens, so keep it on Amazon.
    if parts.scheme != "https" or not (parts.hostname or "").startswith("sellercentral.amazon."):
        raise ConfigurationError(
            f"ISSUES_URL must be an https://sellercentral.amazon.* address, got {url!r}"
        )

    email, password = _get("AMAZON_EMAIL"), _get("AMAZON_PASSWORD")
    if bool(email) != bool(password):
        raise ConfigurationError("Set both AMAZON_EMAIL and AMAZON_PASSWORD, or neither.")

    log_level = (_get("LOG_LEVEL", "INFO") or "INFO").upper()
    if log_level not in _LOG_LEVELS:
        raise ConfigurationError(f"LOG_LEVEL must be a standard level, got {log_level!r}")

    return Settings(
        issues_url=url,
        account_marketplace=_get("ACCOUNT_MARKETPLACE", "United States") or "United States",
        amazon_email=email,
        amazon_password=password,
        auto_login=_get_bool("AMAZON_AUTO_LOGIN", True),
        session_dir=_get_path("SESSION_DIR", "data/session"),
        screenshot_dir=_get_path("SCREENSHOT_DIR", "data/screenshots"),
        inspect_dir=_get_path("INSPECT_DIR", "data/inspect"),
        preview_dir=_get_path("PREVIEW_DIR", "data/preview"),
        state_dir=_get_path("STATE_DIR", "data/state"),
        log_dir=_get_path("LOG_DIR", "logs"),
        selectors_file=_get_path("SELECTORS_FILE", "config/selectors.json"),
        headless=_get_bool("HEADLESS", True),
        browser_timeout_ms=_get_int("BROWSER_TIMEOUT_MS", 60_000, minimum=1_000),
        browser_args=_browser_args(),
        log_level=log_level,
        log_retention_days=_get_int("LOG_RETENTION_DAYS", 30, minimum=1),
    )
