"""Benchmark evaluation: compare reported issues with a ground-truth list of seeded bugs.

Seeded elements carry ``data-gt="<bug id> ..."``. A reported issue matches a bug when

- it is on the bug's page, and
- its element is (inside) the element marked with that bug id, or the bug is page-level, and
- one of its WCAG criteria is among the bug's criteria, or its rule id is listed in the bug.

Each issue counts for at most one bug (the first that matches), so precision is
"reported issues that point at a seeded bug" / "all reported issues".
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel, Field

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
            found = await page.evaluate(_RESOLVE_JS, [i.selector for i in page_issues])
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
