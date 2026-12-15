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
    also_found_by: list[IssueSource] = Field(
        default_factory=list, description="Other agents that reported the same problem."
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


FixStatus = Literal["proposed", "verified", "failed", "unverifiable"]
FixMethod = Literal["rule", "llm"]


class PatchOp(BaseModel):
    """One machine-applicable change to the DOM, used by the verifier.

    Only these operations exist; free-form code from a model is never executed.
    """

    op: Literal["set_attributes", "set_text", "insert_html", "add_css"]
    selector: str | None = None
    attributes: dict[str, str | None] = Field(
        default_factory=dict, description="None removes the attribute."
    )
    text: str | None = None
    html: str | None = Field(default=None, description="Built by AccessAgent, never by a model.")
    position: Literal["beforebegin", "afterbegin", "beforeend", "afterend"] = "beforebegin"
    css: str | None = None


class Fix(BaseModel):
    """A concrete code fix for one issue, and whether it was verified in a browser."""

    id: str
    issue_id: str
    page_url: str
    rule_id: str
    wcag_criterion: str | None
    method: FixMethod
    before_code: str
    fix_code: str
    explanation: str
    patch: list[PatchOp] = Field(default_factory=list)
    status: FixStatus = "proposed"
    verification_note: str | None = None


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
    warnings: list[str] = Field(
        default_factory=list,
        description="Things the reader should know about this page's results (e.g. text that "
        "seems to address the AI).",
    )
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
    wait_seconds: float = Field(default=0.0, description="Time spent waiting for LLM answers.")
    backoff_seconds: float = Field(default=0.0, description="Time spent sleeping before retries.")
    disabled_reason: str | None = Field(
        default=None, description="Why the vision auditor stopped early (configuration, quota)."
    )


class SkippedUrl(BaseModel):
    """A discovered URL that was deliberately not visited."""

    url: str
    reason: Literal["robots_txt", "unsafe_url", "not_html", "max_pages", "time_limit", "off_site"]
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
    duplicates_merged: int = 0
    fixes: list[Fix] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list, description="Scan-level warnings.")
    score: float | None = Field(default=None, description="0-100, see docs/SCORING.md.")
    score_after_fixes: float | None = Field(
        default=None, description="Score if every verified fix were applied."
    )
    timings: dict[str, float] = Field(
        default_factory=dict, description="Seconds per step (profiling), summed over pages."
    )

    def fix_counts(self) -> dict[str, int]:
        """Number of fixes per status (zeros included)."""
        counts = dict.fromkeys(("verified", "failed", "unverifiable", "proposed"), 0)
        for fix in self.fixes:
            counts[fix.status] += 1
        return counts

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
