"""Application settings, loaded from environment variables and an optional `.env` file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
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

    # Browser sandbox limits (per scan, enforced in the request guard)
    max_requests_per_scan: int = Field(default=3000, ge=10, le=100_000)
    max_response_mb: float = Field(default=15.0, gt=0, le=500)
    max_scan_mb: float = Field(default=200.0, gt=0, le=5000)
    browser_js_heap_mb: int = Field(default=512, ge=64, le=8192)

    # Security
    allow_localhost: bool = Field(
        default=False,
        description="Allow loopback targets (localhost, 127.0.0.0/8, ::1). Local testing only.",
    )

    # Output
    save_screenshots: bool = True

    # Agents
    llm_enabled: bool = Field(default=True, description="False = axe + keyboard only (--no-llm).")
    keyboard_enabled: bool = True

    # LLM provider (model names come only from the environment, never from code)
    llm_provider: Literal["gemini", "groq", "ollama"] = "gemini"
    gemini_api_key: SecretStr | None = None
    gemini_text_model: str | None = None
    gemini_vision_model: str | None = None
    gemini_fallback_vision_model: str | None = None
    groq_api_key: SecretStr | None = None
    groq_text_model: str | None = None
    groq_vision_model: str | None = None
    ollama_base_url: str = "http://localhost:11434"
    ollama_text_model: str | None = None
    ollama_vision_model: str | None = None

    llm_max_calls_per_scan: int = Field(default=60, ge=0, le=1000)
    llm_max_retries: int = Field(
        default=2, ge=0, le=10, description="Retries after timeouts / 5xx (model overloaded)."
    )
    llm_rate_limit_retries: int = Field(
        default=6, ge=0, le=30, description="Waits after 429 rate limits (per-minute quota)."
    )
    llm_timeout_seconds: float = Field(default=45.0, gt=0, le=600)
    llm_concurrency: int = Field(default=2, ge=1, le=8, description="LLM calls at the same time.")
    llm_cache_enabled: bool = True
    llm_cache_dir: Path = Path(".cache/llm")
    llm_cache_ttl_days: float = Field(default=30.0, gt=0)

    # Vision auditor
    vision_batch_size: int = Field(default=6, ge=1, le=20)
    vision_max_elements_per_page: int = Field(default=18, ge=0, le=200)
    vision_image_max_px: int = Field(default=384, ge=64, le=1536)
    vision_jpeg_quality: float = Field(default=0.6, gt=0, le=1)
    vision_min_confidence: float = Field(default=0.6, ge=0, le=1)
    vision_max_failed_batches: int = Field(
        default=2,
        ge=0,
        le=100,
        description="Stop vision after N failed batches in a row (0 = never).",
    )

    # Keyboard agent
    keyboard_max_tab_presses: int = Field(default=250, ge=10, le=2000)

    # Fix agent + verifier
    fix_max_issues: int = Field(
        default=40, ge=0, le=500, description="Distinct issues (by markup) that get a fix per scan."
    )

    # Web app (scan history, API limits). Limits are enforced server-side.
    database_path: Path = Path("data/accessagent.db")
    data_dir: Path = Path("data/scans")
    api_max_concurrent_scans: int = Field(default=1, ge=1, le=8)
    api_max_queued_scans: int = Field(default=5, ge=1, le=100)
    api_scans_per_hour_per_ip: int = Field(default=10, ge=1, le=1000)
    api_max_queued_per_ip: int = Field(default=2, ge=1, le=100)
    api_scan_seconds_per_hour_per_ip: int = Field(
        default=1800,
        ge=60,
        le=86_400,
        description="Scan worker time (seconds) one client IP may use per hour.",
    )
    api_llm_calls_per_day: int = Field(
        default=500, ge=0, le=100_000, description="LLM calls all web users may use per day."
    )
    api_llm_calls_per_day_per_ip: int = Field(
        default=100, ge=0, le=100_000, description="LLM calls one client IP may use per day."
    )
    api_keep_scans_days: int = Field(
        default=30,
        ge=0,
        le=3650,
        description="Delete finished scans (results, reports, screenshots) older than this; "
        "0 keeps them for ever.",
    )
    api_allow_llm: bool = Field(default=True, description="Let web users enable the vision AI.")
    trust_proxy_headers: bool = Field(
        default=False,
        description="Use the last X-Forwarded-For entry (added by the trusted proxy) as the "
        "client IP. Only behind trusted reverse proxies (see TRUSTED_PROXY_HOPS).",
    )
    trusted_proxy_hops: int = Field(
        default=1,
        ge=1,
        le=5,
        description="Number of trusted proxies in front of the app that each add an "
        "X-Forwarded-For entry; the client IP is that many entries from the end.",
    )

    log_level: str = "INFO"

    @field_validator(
        "browser_channel",
        "gemini_text_model",
        "gemini_vision_model",
        "gemini_fallback_vision_model",
        "groq_text_model",
        "groq_vision_model",
        "ollama_text_model",
        "ollama_vision_model",
        "gemini_api_key",
        "groq_api_key",
        mode="before",
    )
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (read once)."""
    return Settings()
