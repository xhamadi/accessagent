"""Benchmark evaluation: compare reported issues with a ground-truth list of seeded bugs.

Seeded elements carry ``data-gt="<bug id> ..."``. A reported issue matches a bug when

- it is on the bug's page, and
- its element is (inside) the element marked with that bug id, or the bug is page-level, and
- one of its WCAG criteria is among the bug's criteria, or its rule id is listed in the bug.

Each issue counts for at most one bug (the first that matches), so precision is
"reported issues that point at a seeded bug" / "all reported issues".

The real-website part (:func:`parse_sites`, :func:`summarize_site`, :func:`aggregate`) only
produces aggregate numbers: results are never reported per site.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel, Field

from accessagent.isolated_world import page_eval
from accessagent.models import Issue

logger = logging.getLogger(__name__)

Detector = Literal["axe", "vision", "keyboard", "manual"]

_RESOLVE_JS = """(selectors) => selectors.map((sel) => {
  if (!sel || sel.includes('>>>')) return null;
  let el = null;
  try { el = document.querySelector(sel); } catch (e) { return null; }
  if (!el) return null;
  const marked = el.closest('[data-gt]');
  if (!marked || (marked === document.documentElement && el !== marked)) return null;
  return marked.getAttribute('data-gt');
})"""


class Bug(BaseModel):
    """One seeded bug from ``ground_truth.json``."""

    id: str
    page: str
    criteria: list[str]
    expected: Detector
    rules: list[str] = Field(default_factory=list)
    page_level: bool = False
    description: str


class GroundTruth(BaseModel):
    """The ground-truth file."""

    description: str = ""
    bugs: list[Bug]


class ToolScore(BaseModel):
    """Metrics for one tool configuration."""

    tool: str
    issues_reported: int
    issues_matched: int
    bugs_found: int
    bugs_total: int
    precision: float | None
    recall: float
    f1: float | None
    found: list[str]
    missed: list[str]
    recall_by_expected: dict[str, str]
    unmatched: list[dict[str, str]]


def load_ground_truth(path: Path) -> GroundTruth:
    """Read and validate a ground-truth file."""
    return GroundTruth.model_validate(json.loads(path.read_text(encoding="utf-8")))


def page_name(url: str) -> str:
    """``http://host/dir/news.html?x`` -> ``news.html``; the site root is ``index.html``."""
    path = urlsplit(url).path
    name = path.rsplit("/", 1)[-1]
    return name or "index.html"


async def resolve_markers(context: BrowserContext, issues: list[Issue]) -> dict[str, list[str]]:
    """Map issue id -> bug ids on the element its selector points at (opens each page once)."""
    by_page: dict[str, list[Issue]] = {}
    for issue in issues:
        by_page.setdefault(issue.page_url, []).append(issue)
    markers: dict[str, list[str]] = {}
    for url, page_issues in by_page.items():
        page = await context.new_page()
        try:
            await page.goto(url, wait_until="load")
            found = await page_eval(page, _RESOLVE_JS, [i.selector for i in page_issues])
        except PlaywrightError as exc:
            logger.warning("Could not resolve selectors on %s: %s", url, exc)
            found = [None] * len(page_issues)
        finally:
            await page.close()
        for issue, value in zip(page_issues, found, strict=True):
            markers[issue.id] = value.split() if value else []
    return markers


def issue_matches(issue: Issue, bug: Bug, markers: list[str]) -> bool:
    """True if ``issue`` points at ``bug`` (see the module docstring)."""
    if page_name(issue.page_url) != bug.page:
        return False
    if not bug.page_level and bug.id not in markers:
        return False
    return bool(set(issue.wcag_criteria) & set(bug.criteria)) or issue.rule_id in bug.rules


def score(
    tool: str, issues: list[Issue], truth: GroundTruth, markers: dict[str, list[str]]
) -> ToolScore:
    """Compute precision, recall and the lists of found / missed bugs for one tool."""
    found: set[str] = set()
    matched = 0
    unmatched: list[dict[str, str]] = []
    for issue in issues:
        hit = next(
            (b for b in truth.bugs if issue_matches(issue, b, markers.get(issue.id, []))), None
        )
        if hit is None:
            unmatched.append(
                {
                    "page": page_name(issue.page_url),
                    "rule_id": issue.rule_id,
                    "source": issue.source,
                    "selector": issue.selector,
                    "title": issue.title,
                }
            )
            continue
        matched += 1
        found.add(hit.id)
    by_expected: dict[str, str] = {}
    for kind in ("axe", "vision", "keyboard", "manual"):
        bugs = [b for b in truth.bugs if b.expected == kind]
        if bugs:
            by_expected[kind] = f"{sum(b.id in found for b in bugs)}/{len(bugs)}"
    total = len(truth.bugs)
    precision = matched / len(issues) if issues else None
    recall = len(found) / total if total else 0.0
    return ToolScore(
        tool=tool,
        issues_reported=len(issues),
        issues_matched=matched,
        bugs_found=len(found),
        bugs_total=total,
        precision=round(precision, 3) if precision is not None else None,
        recall=round(recall, 3),
        f1=f1_score(precision, recall),
        found=sorted(found),
        missed=sorted(b.id for b in truth.bugs if b.id not in found),
        recall_by_expected=by_expected,
        unmatched=unmatched,
    )


def f1_score(precision: float | None, recall: float) -> float | None:
    """Harmonic mean of precision and recall (None without reported issues)."""
    if precision is None:
        return None
    if precision + recall == 0:
        return 0.0
    return round(2 * precision * recall / (precision + recall), 3)


def axe_only(issues: list[Issue]) -> list[Issue]:
    """Issues axe-core reported (also those merged into another agent's finding)."""
    return [i for i in issues if i.source == "axe" or "axe" in i.also_found_by]


# --- real-website benchmark (aggregate only) ------------------------------------------------


class Site(BaseModel):
    """One line of ``benchmark/sites.txt``."""

    category: str
    url: str


def parse_sites(text: str) -> list[Site]:
    """Parse ``<category> <url>`` lines; ``#`` starts a comment, blank lines are ignored."""
    sites: list[Site] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2 or not parts[1].startswith(("http://", "https://")):
            raise ValueError(f"sites.txt line {number}: expected '<category> <http(s) URL>'")
        sites.append(Site(category=parts[0], url=parts[1]))
    return sites


class SiteRun(BaseModel):
    """What one scan of one real site produced (stored per site, never published per site)."""

    category: str
    url: str
    mode: Literal["no-llm", "llm"]
    pages_scanned: int
    duration_seconds: float
    error: str | None = None
    axe_issues: int = 0
    all_issues: int = 0
    by_source: dict[str, int] = Field(default_factory=dict)
    only_found_by_new_agents: int = 0
    fixes: dict[str, int] = Field(default_factory=dict)
    llm_calls: int = 0
    llm_disabled_reason: str | None = None


def summarize_site(category: str, result) -> SiteRun:
    """Turn a :class:`~accessagent.models.ScanResult` into the numbers we aggregate."""
    by_source: dict[str, int] = {}
    for issue in result.issues:
        by_source[issue.source] = by_source.get(issue.source, 0) + 1
    axe = axe_only(result.issues)
    scanned = [p for p in result.pages if not p.error]
    error = None
    if not scanned:
        if any(s.reason == "robots_txt" for s in result.skipped) and not result.pages:
            error = "robots.txt disallows crawling"
        elif any(s.reason == "off_site" for s in result.skipped) and not result.pages:
            error = "start page redirected to another site"
        elif result.pages and "timed out" in (result.pages[0].error or ""):
            error = "start page timed out"
        elif result.pages and (result.pages[0].error or "").startswith("HTTP "):
            error = f"start page refused ({result.pages[0].error})"
        else:
            error = "start page did not load"
    return SiteRun(
        category=category,
        url=result.target_url,
        mode="llm" if "vision" in result.agents else "no-llm",
        pages_scanned=len(scanned),
        duration_seconds=result.duration_seconds,
        error=error,
        axe_issues=len(axe),
        all_issues=len(result.issues),
        by_source=by_source,
        only_found_by_new_agents=len(result.issues) - len(axe),
        fixes=result.fix_counts() if result.fixes else {},
        llm_calls=result.llm.calls if result.llm else 0,
        llm_disabled_reason=result.llm.disabled_reason if result.llm else None,
    )


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    middle = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return round(middle, 1)


def aggregate(runs: list[SiteRun]) -> dict[str, Any]:
    """Aggregate numbers overall and per category. Contains no URLs."""

    def block(group: list[SiteRun]) -> dict[str, Any]:
        ok = [r for r in group if r.error is None and r.pages_scanned > 0]
        fixes: dict[str, int] = {}
        for run in ok:
            for status, count in run.fixes.items():
                fixes[status] = fixes.get(status, 0) + count
        tested = fixes.get("verified", 0) + fixes.get("failed", 0)
        excluded: dict[str, int] = {}
        for run in group:
            if run not in ok:
                reason = run.error or "no pages scanned"
                excluded[reason] = excluded.get(reason, 0) + 1
        return {
            "sites": len(group),
            "sites_scanned": len(ok),
            "sites_excluded": excluded,
            "pages": sum(r.pages_scanned for r in ok),
            "median_issues_axe_only": _median([r.axe_issues for r in ok]),
            "median_issues_accessagent": _median([r.all_issues for r in ok]),
            "total_issues_axe_only": sum(r.axe_issues for r in ok),
            "total_issues_accessagent": sum(r.all_issues for r in ok),
            "issues_only_from_vision_or_keyboard": sum(r.only_found_by_new_agents for r in ok),
            "sites_with_extra_findings": sum(r.only_found_by_new_agents > 0 for r in ok),
            "fixes": fixes,
            "fix_verification_rate": round(fixes.get("verified", 0) / tested, 3)
            if tested
            else None,
            "median_seconds_per_site": _median([r.duration_seconds for r in ok]),
            "llm_calls": sum(r.llm_calls for r in ok),
        }

    categories = sorted({r.category for r in runs})
    return {
        "overall": block(runs),
        "by_category": {c: block([r for r in runs if r.category == c]) for c in categories},
    }
