"""Pydantic data model shared by all agents and written to JSON."""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, computed_field


class Severity(StrEnum):
    """Issue severity, aligned with axe-core impact levels (most severe first)."""

    CRITICAL = "critical"
    SERIOUS = "serious"
    MODERATE = "moderate"
    MINOR = "minor"

    @property
    def rank(self) -> int:
        """0 for critical ... 3 for minor; useful for sorting."""
        return list(Severity).index(self)


IssueSource = Literal["axe", "vision", "keyboard"]
StopReason = Literal["completed", "max_pages", "time_limit"]


class Issue(BaseModel):
    """One accessibility problem on one element of one page."""

    id: str
    page_url: str
    rule_id: str
    wcag_criteria: list[str] = Field(default_factory=list, description='e.g. ["1.4.3"]')
    wcag_level: Literal["A", "AA", "AAA"] | None = None
    severity: Severity
    selector: str
    html_snippet: str
    title: str
    description: str
    failure_summary: str | None = None
    help_url: str | None = None
    source: IssueSource
    confidence: float | None = Field(
        default=None, ge=0, le=1, description="Model confidence (vision issues only)."
    )
    evidence_path: str | None = Field(
        default=None, description="Cropped screenshot of the element (vision issues)."
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def wcag_criterion(self) -> str | None:
        """Primary WCAG success criterion (first one), or None for non-WCAG rules."""
        return self.wcag_criteria[0] if self.wcag_criteria else None

    @staticmethod
    def make_id(*parts: str) -> str:
        """Stable short id derived from the identifying parts of an issue."""
        digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
        return digest[:12]


class Page(BaseModel):
    """A page that the crawler attempted to visit."""

    url: str
    final_url: str | None = None
    status_code: int | None = None
    title: str | None = None
    depth: int = 0
    found_via: Literal["start", "link", "sitemap", "redirect"] = "link"
    screenshot_path: str | None = None
    issue_count: int = 0
    needs_review_count: int = 0
    load_time_ms: int | None = None
    error: str | None = None
    agent_errors: list[str] = Field(
        default_factory=list, description="Non-fatal failures of individual agents on this page."
    )
    vision_elements_reviewed: int = 0
    focus_order: list[str] = Field(
        default_factory=list, description="Selectors in the order Tab visited them."
    )
    keyboard_traversal_complete: bool | None = None


class LLMUsage(BaseModel):
    """How the LLM was used during a scan (no secrets)."""

    provider: str
    vision_model: str | None = None
    calls: int = 0
    cache_hits: int = 0
    max_calls: int = 0
    budget_exhausted: bool = False
    errors: int = 0
    disabled_reason: str | None = Field(
        default=None, description="Why the vision auditor stopped early (configuration, quota)."
    )


class SkippedUrl(BaseModel):
    """A discovered URL that was deliberately not visited."""

    url: str
    reason: Literal["robots_txt", "unsafe_url", "not_html", "max_pages", "time_limit"]
    detail: str | None = None


class ScanResult(BaseModel):
    """Everything one scan produced."""

    scan_id: str
    target_url: str
    started_at: datetime
    finished_at: datetime
    stop_reason: StopReason
    max_pages: int
    browser: str
    axe_version: str | None = None
    pages: list[Page] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    skipped: list[SkippedUrl] = Field(default_factory=list)
    blocked_requests: list[str] = Field(
        default_factory=list, description="Browser requests blocked by the URL safety guard."
    )
    agents: list[str] = Field(default_factory=list, description='e.g. ["axe", "vision"]')
    llm: LLMUsage | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def duration_seconds(self) -> float:
        return round((self.finished_at - self.started_at).total_seconds(), 2)

    def issues_by_severity(self, source: IssueSource | None = None) -> dict[Severity, int]:
        """Issue counts for every severity level (zeros included), most severe first."""
        counts = dict.fromkeys(Severity, 0)
        for issue in self.issues:
            if source is None or issue.source == source:
                counts[issue.severity] += 1
        return counts
