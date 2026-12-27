"""Configuration, data models, and logging utilities for VTU Internship Alert Bot."""

from __future__ import annotations

import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from dotenv import load_dotenv

DEFAULT_BASE_URL = "https://vtu.internyet.in"
DEFAULT_TARGET_URL = (
    "https://vtu.internyet.in/internships?internshipType=Free&internshipMode=Remote"
)
DEFAULT_STATE_FILE = "data/internships.json"


def normalize_url(url: str, base_url: str = DEFAULT_BASE_URL) -> str:
    """Return a canonical URL stripped of trailing slashes, query, and fragments."""
    raw = (url or "").strip()
    if not raw:
        return ""
    if raw.startswith("/"):
        raw = f"{base_url.rstrip('/')}{raw}"
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((scheme, netloc, path, "", "", ""))


@dataclass(slots=True)
class Internship:
    """Normalized representation of a VTU InternYet internship listing."""

    id: str
    title: str
    company: str
    url: str
    duration: str
    deadline: str
    internship_type: str
    work_mode: str
    description: str = ""
    slug: str = ""
    is_under_scrutiny: bool = False
    is_application_enabled: bool = True
    alert_reason: str = ""

    @property
    def is_open_for_application(self) -> bool:
        """Return True when applications are open (Apply Now, not Under Scrutiny)."""
        return bool(self.is_application_enabled) and not bool(self.is_under_scrutiny)

    @property
    def canonical_url(self) -> str:
        """Canonical URL used for deduplication and direct links."""
        return normalize_url(self.url)

    @property
    def unique_key(self) -> str:
        """Primary persistent identifier for this internship."""
        clean_id = (self.id or "").strip()
        if clean_id:
            return clean_id
        if self.slug:
            return self.slug.strip()
        return self.canonical_url

    def to_dict(self) -> dict[str, Any]:
        """Serialize internship fields to a JSON-safe dictionary."""
        data = asdict(self)
        data["url"] = self.canonical_url or self.url
        if not data.get("alert_reason"):
            data.pop("alert_reason", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Internship:
        """Deserialize an Internship from a dictionary."""
        return cls(
            id=str(data.get("id", "")).strip(),
            title=str(data.get("title", "")).strip(),
            company=str(data.get("company", "")).strip(),
            url=str(data.get("url", "")).strip(),
            duration=str(data.get("duration", "")).strip(),
            deadline=str(data.get("deadline", "")).strip(),
            internship_type=str(data.get("internship_type", "")).strip(),
            work_mode=str(data.get("work_mode", "")).strip(),
            description=str(data.get("description", "")).strip(),
            slug=str(data.get("slug", "")).strip(),
            is_under_scrutiny=bool(data.get("is_under_scrutiny", False)),
            is_application_enabled=bool(data.get("is_application_enabled", True)),
            alert_reason=str(data.get("alert_reason", "")).strip(),
        )


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime configuration loaded from environment variables."""

    target_url: str = DEFAULT_TARGET_URL
    base_url: str = DEFAULT_BASE_URL
    internship_type_filter: str = "Free"
    internship_mode_filter: str = "Remote"
    state_file_path: Path = Path(DEFAULT_STATE_FILE)
    scrape_timeout_ms: int = 45_000
    scrape_max_retries: int = 3
    scrape_backoff_seconds: float = 2.0
    scrape_scroll_pause_ms: int = 1_500
    scrape_max_scrolls: int = 30
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    smtp_timeout_seconds: int = 30
    email_max_retries: int = 3
    email_backoff_seconds: float = 2.0
    email_user: str = ""
    email_app_password: str = ""
    email_receiver: str = ""
    log_level: str = "INFO"

    @property
    def receivers(self) -> list[str]:
        """Parse comma-separated receiver email addresses."""
        return [addr.strip() for addr in self.email_receiver.split(",") if addr.strip()]

    @classmethod
    def from_env(cls, load_dotenv_file: bool = True) -> Settings:
        """Build Settings from environment variables (and optional .env file)."""
        if load_dotenv_file:
            load_dotenv(override=False)

        return cls(
            target_url=os.getenv("TARGET_URL", DEFAULT_TARGET_URL).strip()
            or DEFAULT_TARGET_URL,
            base_url=os.getenv("BASE_URL", DEFAULT_BASE_URL).strip()
            or DEFAULT_BASE_URL,
            internship_type_filter=os.getenv("INTERNSHIP_TYPE_FILTER", "Free").strip()
            or "Free",
            internship_mode_filter=os.getenv("INTERNSHIP_MODE_FILTER", "Remote").strip()
            or "Remote",
            state_file_path=Path(
                os.getenv("STATE_FILE_PATH", DEFAULT_STATE_FILE).strip()
                or DEFAULT_STATE_FILE
            ),
            scrape_timeout_ms=int(os.getenv("SCRAPE_TIMEOUT_MS", "45000")),
            scrape_max_retries=int(os.getenv("SCRAPE_MAX_RETRIES", "3")),
            scrape_backoff_seconds=float(os.getenv("SCRAPE_BACKOFF_SECONDS", "2.0")),
            scrape_scroll_pause_ms=int(os.getenv("SCRAPE_SCROLL_PAUSE_MS", "1500")),
            scrape_max_scrolls=int(os.getenv("SCRAPE_MAX_SCROLLS", "30")),
            smtp_host=os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
            or "smtp.gmail.com",
            smtp_port=int(os.getenv("SMTP_PORT", "465")),
            smtp_timeout_seconds=int(os.getenv("SMTP_TIMEOUT_SECONDS", "30")),
            email_max_retries=int(os.getenv("EMAIL_MAX_RETRIES", "3")),
            email_backoff_seconds=float(os.getenv("EMAIL_BACKOFF_SECONDS", "2.0")),
            email_user=os.getenv("EMAIL_USER", "").strip(),
            email_app_password=os.getenv("EMAIL_APP_PASSWORD", "").strip(),
            email_receiver=os.getenv("EMAIL_RECEIVER", "").strip(),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        )


def configure_logging(level: str = "INFO") -> None:
    """Configure application-wide structured logging."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        force=True,
    )


def mask_email(email: str) -> str:
    """Mask an email address before logging to avoid exposing credentials."""
    cleaned = (email or "").strip()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", 1)
    prefix = local[:2] if len(local) > 2 else local[:1]
    return f"{prefix}***@{domain}"
