"""Application settings, loaded from environment variables and an optional `.env` file."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration; each field maps to an upper-case env var (MAX_PAGES_PER_SCAN)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Browser
    browser_channel: str | None = Field(
        default=None,
        description='Playwright channel. None = bundled Chromium; "msedge" = installed Edge.',
    )
    headless: bool = True
    viewport_width: int = Field(default=1280, ge=320, le=3840)
    viewport_height: int = Field(default=800, ge=240, le=2160)

    # Scan limits (always enforced server-side)
    max_pages_per_scan: int = Field(default=10, ge=1, le=200)
    scan_timeout_seconds: float = Field(default=300.0, gt=0, le=3600)
    page_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    crawl_delay_seconds: float = Field(default=1.0, ge=0, le=60)
    max_robots_crawl_delay_seconds: float = Field(default=10.0, ge=0, le=60)
    user_agent: str = "AccessAgent/0.1 (+https://github.com/<your-user>/accessagent)"

    # Security
    allow_localhost: bool = Field(
        default=False,
        description="Allow loopback targets (localhost, 127.0.0.0/8, ::1). Local testing only.",
    )

    # Output
    save_screenshots: bool = True

    log_level: str = "INFO"

    @field_validator("browser_channel", mode="before")
    @classmethod
    def _empty_channel_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (read once)."""
    return Settings()
