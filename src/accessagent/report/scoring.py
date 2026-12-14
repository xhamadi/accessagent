"""Accessibility score (0-100), documented in docs/SCORING.md.

Each scanned page starts at 100 and loses points per issue on it, weighted by severity
(critical 15, serious 8, moderate 3, minor 1), with a floor of 0. The site score is the mean of
the page scores. "After fixes" is the same score with every issue that has a ``verified`` fix
removed, i.e. what the site would score if the verified fixes were applied.
"""

from __future__ import annotations

from collections import defaultdict

from accessagent.models import Fix, Issue, Page, Severity

WEIGHTS: dict[Severity, int] = {
    Severity.CRITICAL: 15,
    Severity.SERIOUS: 8,
    Severity.MODERATE: 3,
    Severity.MINOR: 1,
}


def page_scores(pages: list[Page], issues: list[Issue]) -> dict[str, float]:
    """Score per successfully scanned page (keyed by the page's final URL)."""
    penalty: dict[str, int] = defaultdict(int)
    for issue in issues:
        penalty[issue.page_url] += WEIGHTS[issue.severity]
    scores = {}
    for page in pages:
        if page.error is not None:
            continue
        url = page.final_url or page.url
        scores[url] = float(max(0, 100 - penalty.get(url, 0)))
    return scores


def site_score(pages: list[Page], issues: list[Issue]) -> float | None:
    scores = page_scores(pages, issues)
    if not scores:
        return None
    return round(sum(scores.values()) / len(scores), 1)


def score_after_fixes(pages: list[Page], issues: list[Issue], fixes: list[Fix]) -> float | None:
    verified = {fix.issue_id for fix in fixes if fix.status == "verified"}
    return site_score(pages, [i for i in issues if i.id not in verified])


def grade(score: float | None) -> str:
    """A short word for the score, for the report header."""
    if score is None:
        return "n/a"
    if score >= 90:
        return "good"
    if score >= 70:
        return "needs work"
    return "poor"
