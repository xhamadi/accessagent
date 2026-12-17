"""Standalone HTML report (Jinja2, autoescaped).

Every value from the scanned site (URLs, titles, selectors, HTML snippets, model text) is escaped
by Jinja2 autoescaping; no template uses ``|safe`` on scanned data. Evidence crops are embedded as
``data:`` URIs so the file works offline and can be emailed.
"""

from __future__ import annotations

import base64
import re
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path
from typing import Any

from jinja2 import Environment, PackageLoader, select_autoescape

from accessagent import __version__
from accessagent.models import Fix, Issue, Page, ScanResult, Severity
from accessagent.report.scoring import grade, page_scores
from accessagent.wcag import Criterion, get_criterion, understanding_url

SOURCE_LABELS = {
    "axe": "axe-core rules",
    "vision": "Vision AI",
    "keyboard": "Keyboard test",
}
STATUS_LABELS = {
    "verified": "Verified in browser",
    "failed": "Failed verification",
    "unverifiable": "Not verifiable",
    "proposed": "Not verified",
}
MAX_EMBED_BYTES = 200_000


def http_url(value: str | None) -> str:
    """Only http(s) URLs may become links; anything else (javascript:, data:) becomes '#'."""
    text = (value or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else "#"


@cache
def _environment() -> Environment:
    env = Environment(
        loader=PackageLoader("accessagent.report", "templates"),
        autoescape=select_autoescape(default=True, default_for_string=True),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["http_url"] = http_url
    return env


def _data_uri(evidence_path: str | None, base: Path | None) -> str | None:
    """Embed an evidence JPEG, refusing paths outside ``base``."""
    if not evidence_path or base is None:
        return None
    root = base.resolve()
    path = (root / evidence_path).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > MAX_EMBED_BYTES:
        return None
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def page_titles(pages: list[Page]) -> dict[str, str]:
    """Page title by URL (and final URL), used as link text instead of a bare address."""
    titles: dict[str, str] = {}
    for page in pages:
        title = " ".join((page.title or "").split())
        if title:
            titles[page.url] = title
            if page.final_url:
                titles.setdefault(page.final_url, title)
    return titles


def build_context(result: ScanResult, evidence_base: Path | None) -> dict[str, Any]:
    """Everything the template needs, precomputed in Python."""
    fixes: dict[str, Fix] = {fix.issue_id: fix for fix in result.fixes}
    titles = page_titles(result.pages)
    by_severity: dict[Severity, list[dict[str, Any]]] = defaultdict(list)
    for issue in sorted(result.issues, key=lambda i: (i.severity.rank, i.page_url, i.rule_id)):
        view = _issue_view(issue, fixes.get(issue.id), evidence_base)
        view["page_title"] = titles.get(issue.page_url)
        by_severity[issue.severity].append(view)
    scores = page_scores(result.pages, result.issues)
    per_page = Counter(issue.page_url for issue in result.issues)
    pages = [
        {
            "url": url,
            "title": titles.get(url),
            "score": score,
            "issues": per_page.get(url, 0),
        }
        for url, score in sorted(scores.items(), key=lambda item: item[1])
    ]
    sources = [
        {"name": SOURCE_LABELS.get(s, s), "counts": result.issues_by_severity(s)}  # type: ignore[arg-type]
        for s in ("axe", "vision", "keyboard")
        if s in result.agents
    ]
    return {
        "r": result,
        "version": __version__,
        "grade": grade(result.score),
        "severities": list(Severity),
        "severity_counts": result.issues_by_severity(),
        "by_severity": [(s, by_severity[s]) for s in Severity if by_severity.get(s)],
        "pages": pages,
        "failed_pages": [p for p in result.pages if p.error],
        "sources": sources,
        "fix_counts": result.fix_counts() if result.fixes else None,
        "status_labels": STATUS_LABELS,
    }


_ELEMENT_KINDS = {
    "a": "link",
    "area": "image map area",
    "button": "button",
    "iframe": "embedded frame",
    "img": "image",
    "input": "form field",
    "select": "drop-down list",
    "svg": "graphic",
    "textarea": "text box",
    "video": "video",
}
_FIRST_TAG = re.compile(r"\s*<([a-zA-Z][a-zA-Z0-9-]*)")


def element_kind(html_snippet: str) -> str:
    """A plain name for the element in a snippet ("link", "image", ...), from a fixed list.

    Used in the evidence image's alt text; never returns page-controlled text.
    """
    match = _FIRST_TAG.match(html_snippet or "")
    return _ELEMENT_KINDS.get(match.group(1).lower(), "element") if match else "element"


def evidence_alt(issue: Issue, criterion: Criterion | None) -> str:
    """Alt text for an issue's screenshot, built only from AccessAgent's own words."""
    kind = element_kind(issue.html_snippet)
    if criterion:
        return f"Screenshot of the {kind} that fails WCAG {criterion.number} {criterion.name}"
    return f"Screenshot of the {kind} with this issue"


def _issue_view(issue: Issue, fix: Fix | None, base: Path | None) -> dict[str, Any]:
    criterion = get_criterion(issue.wcag_criterion) if issue.wcag_criterion else None
    return {
        "evidence_alt": evidence_alt(issue, criterion),
        "issue": issue,
        "criterion": criterion,
        "criterion_url": understanding_url(criterion.number) if criterion else issue.help_url,
        "source": SOURCE_LABELS.get(issue.source, issue.source),
        "also": [SOURCE_LABELS.get(s, s) for s in issue.also_found_by],
        "evidence": _data_uri(issue.evidence_path, base),
        "fix": fix,
    }


def render_report(result: ScanResult, evidence_base: Path | None = None) -> str:
    """The full standalone HTML report as a string."""
    template = _environment().get_template("report.html.j2")
    context = build_context(result, evidence_base)
    return template.render(**context)


def save_report(result: ScanResult, path: Path, evidence_base: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_report(result, evidence_base), encoding="utf-8")
