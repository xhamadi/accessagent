"""Rule auditor: runs axe-core in a live page and converts violations into :class:`Issue` objects.

axe-core is not downloaded at runtime: we use the ``axe.min.js`` bundled with the
``axe-playwright-python`` package.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from typing import Any

from playwright.async_api import Page as PlaywrightPage

from accessagent.isolated_world import page_eval, world
from accessagent.models import Issue, Severity

logger = logging.getLogger(__name__)

# WCAG 2.0, 2.1 and 2.2 at levels A and AA. (axe-core has no rules tagged "wcag22a".)
WCAG_TAGS: tuple[str, ...] = ("wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa")

AXE_OPTIONS: dict[str, Any] = {
    "runOnly": {"type": "tag", "values": list(WCAG_TAGS)},
    "resultTypes": ["violations"],
    "iframes": False,
}

MAX_SNIPPET_CHARS = 500

_CRITERION_TAG = re.compile(r"^wcag(\d)(\d)(\d{1,2})$")
_LEVEL_TAG = re.compile(r"^wcag2\d?(a{1,3})$")

_RUN_AXE_JS = "options => axe.run(document, options)"


@lru_cache(maxsize=1)
def axe_source() -> str:
    """The bundled axe-core script (read once, as UTF-8)."""
    return (files("axe_playwright_python") / "axe.min.js").read_text(encoding="utf-8")


def axe_version() -> str | None:
    match = re.search(r"axe v([\d.]+)", axe_source()[:200])
    return match.group(1) if match else None


def wcag_criteria_from_tags(tags: list[str]) -> list[str]:
    """``["wcag2aa", "wcag143"]`` -> ``["1.4.3"]``."""
    criteria = []
    for tag in tags:
        match = _CRITERION_TAG.match(tag)
        if match:
            criteria.append(".".join(match.groups()))
    return criteria


def wcag_level_from_tags(tags: list[str]) -> str | None:
    """Return the conformance level ("A", "AA" or "AAA") encoded in axe tags."""
    levels = [m.group(1).upper() for t in tags if (m := _LEVEL_TAG.match(t))]
    return min(levels, key=len) if levels else None


def _format_target(target: list[Any]) -> str:
    # axe uses nested lists for elements inside iframes / shadow DOM.
    parts = [" ".join(t) if isinstance(t, list) else str(t) for t in target]
    return " >>> ".join(parts)


def _severity(impact: str | None) -> Severity:
    try:
        return Severity(impact or "moderate")
    except ValueError:
        return Severity.MODERATE


def violations_to_issues(page_url: str, violations: list[dict[str, Any]]) -> list[Issue]:
    """Convert raw axe ``violations`` into one :class:`Issue` per failing element."""
    issues: list[Issue] = []
    for violation in violations:
        tags = violation.get("tags", [])
        criteria = wcag_criteria_from_tags(tags)
        level = wcag_level_from_tags(tags)
        for node in violation.get("nodes", []):
            selector = _format_target(node.get("target", []))
            issues.append(
                Issue(
                    id=Issue.make_id("axe", page_url, violation["id"], selector),
                    page_url=page_url,
                    rule_id=violation["id"],
                    wcag_criteria=criteria,
                    wcag_level=level,  # type: ignore[arg-type]
                    severity=_severity(node.get("impact") or violation.get("impact")),
                    selector=selector,
                    html_snippet=(node.get("html") or "")[:MAX_SNIPPET_CHARS],
                    title=violation.get("help", violation["id"]),
                    description=violation.get("description", ""),
                    failure_summary=node.get("failureSummary"),
                    help_url=violation.get("helpUrl"),
                    source="axe",
                )
            )
    return issues


async def inject_axe(page: PlaywrightPage) -> None:
    """Load our bundled axe-core into the page's isolated world (once per document).

    Never into the page's own world: a page could define its own ``window.axe`` first.
    """
    if not await page_eval(page, "() => typeof window.axe !== 'undefined'"):
        await world(page).run_script(axe_source())


async def run_axe(page: PlaywrightPage) -> dict[str, Any]:
    """Inject axe-core into the page's isolated world (if needed) and return its results."""
    await inject_axe(page)
    return await page_eval(page, _RUN_AXE_JS, AXE_OPTIONS)


@dataclass(frozen=True)
class AuditResult:
    issues: list[Issue]
    needs_review: int
    """Number of axe rules that could not decide automatically ("incomplete")."""


async def audit_page(page: PlaywrightPage, page_url: str) -> AuditResult:
    """Run the axe-core WCAG 2.2 A/AA rules on a loaded page."""
    results = await run_axe(page)
    issues = violations_to_issues(page_url, results.get("violations", []))
    logger.debug("axe found %d issues on %s", len(issues), page_url)
    return AuditResult(issues=issues, needs_review=len(results.get("incomplete", [])))
