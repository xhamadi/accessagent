"""Scoring and the HTML report."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from accessagent.models import Fix, Issue, Page, ScanResult, Severity
from accessagent.report.html import _data_uri, http_url, render_report
from accessagent.report.scoring import grade, page_scores, score_after_fixes, site_score


def issue(page: str, severity: Severity, n: int = 0, **update) -> Issue:
    data = {
        "id": f"{page}-{severity}-{n}",
        "page_url": page,
        "rule_id": "image-alt",
        "wcag_criteria": ["1.1.1"],
        "severity": severity,
        "selector": f"img:nth-of-type({n})",
        "html_snippet": "<img>",
        "title": "Images must have alternative text",
        "description": "d",
        "source": "axe",
    }
    return Issue(**(data | update))


PAGES = [
    Page(url="https://a.test/"),
    Page(url="https://a.test/b"),
    Page(url="https://a.test/x", error="404"),
]


def test_page_and_site_scores() -> None:
    issues = [
        issue("https://a.test/", Severity.CRITICAL),
        issue("https://a.test/", Severity.MINOR, 1),
        *(issue("https://a.test/b", Severity.SERIOUS, n) for n in range(20)),
    ]
    scores = page_scores(PAGES, issues)
    assert scores == {"https://a.test/": 84.0, "https://a.test/b": 0.0}  # failed page excluded
    assert site_score(PAGES, issues) == 42.0
    assert site_score([], issues) is None


def test_score_after_verified_fixes() -> None:
    bad = issue("https://a.test/", Severity.CRITICAL)
    fix = Fix(
        id="f", issue_id=bad.id, page_url=bad.page_url, rule_id="image-alt",
        wcag_criterion="1.1.1", method="rule", before_code="", fix_code="x",
        explanation="x", status="verified",
    )  # fmt: skip
    assert site_score(PAGES[:1], [bad]) == 85.0
    assert score_after_fixes(PAGES[:1], [bad], [fix]) == 100.0
    assert (
        score_after_fixes(PAGES[:1], [bad], [fix.model_copy(update={"status": "failed"})]) == 85.0
    )


def test_grade() -> None:
    assert grade(95) == "good"
    assert grade(75) == "needs work"
    assert grade(10) == "poor"
    assert grade(None) == "n/a"


def test_http_url_filter_blocks_script_urls() -> None:
    assert http_url("https://a.test/") == "https://a.test/"
    assert http_url("javascript:alert(1)") == "#"
    assert http_url(" JAVASCRIPT:alert(1)") == "#"
    assert http_url(None) == "#"


def test_evidence_embedding_refuses_paths_outside_base(tmp_path: Path) -> None:
    (tmp_path / "scan").mkdir()
    (tmp_path / "scan" / "ok.jpg").write_bytes(b"\xff\xd8jpeg")
    (tmp_path / "secret.jpg").write_bytes(b"\xff\xd8secret")
    base = tmp_path / "scan"
    assert _data_uri("ok.jpg", base).startswith("data:image/jpeg;base64,")
    assert _data_uri("../secret.jpg", base) is None
    assert _data_uri(str(tmp_path / "secret.jpg"), base) is None
    assert _data_uri("ok.txt", base) is None


def test_report_is_escaped_and_has_landmarks(tmp_path: Path) -> None:
    hostile = '"><script>alert(1)</script>'
    now = datetime.now(UTC)
    result = ScanResult(
        scan_id="s",
        target_url="https://a.test/",
        started_at=now,
        finished_at=now,
        stop_reason="completed",
        max_pages=1,
        browser="x",
        pages=[Page(url="https://a.test/")],
        issues=[
            issue(
                "https://a.test/",
                Severity.SERIOUS,
                title=hostile,
                description=hostile,
                html_snippet=hostile,
                selector=hostile,
                help_url="javascript:alert(1)",
                wcag_criteria=[],
            )
        ],
        agents=["axe"],
        score=92.0,
    )
    html = render_report(result, tmp_path)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert 'href="javascript:' not in html
    assert '<html lang="en">' in html
    assert '<main id="main"' in html
    assert "Skip to the issues" in html
    assert "92" in html


def test_page_links_use_page_titles_and_evidence_alt_names_the_issue(tmp_path: Path) -> None:
    """Regression: AccessAgent's audit of its own reports flagged bare-URL link text (2.4.4)
    and a generic evidence alt text (1.1.1)."""
    (tmp_path / "e1.jpg").write_bytes(b"\xff\xd8jpeg")
    now = datetime.now(UTC)
    result = ScanResult(
        scan_id="s",
        target_url="https://a.test/",
        started_at=now,
        finished_at=now,
        stop_reason="completed",
        max_pages=2,
        browser="x",
        pages=[Page(url="https://a.test/", title="Home <shop>"), Page(url="https://a.test/b")],
        issues=[
            issue("https://a.test/", Severity.SERIOUS, evidence_path="e1.jpg"),
            issue("https://a.test/b", Severity.MINOR, n=1),
        ],
        agents=["axe"],
        score=90.0,
    )
    html = render_report(result, tmp_path)
    assert '<a href="https://a.test/">Home &lt;shop&gt;</a>' in html
    assert '<a href="https://a.test/">https://a.test/</a>' not in html
    # A page without a title keeps its address as the link text.
    assert '<a href="https://a.test/b">https://a.test/b</a>' in html
    # Built only from AccessAgent's own WCAG data, never from page-derived text.
    assert 'alt="Screenshot of the image that fails WCAG 1.1.1 Non-text Content"' in html


def test_evidence_alt_names_the_element_from_a_fixed_list() -> None:
    from accessagent.report.html import element_kind

    assert element_kind('<a href="/">x</a>') == "link"
    assert element_kind("  <INPUT type=text>") == "form field"
    assert element_kind("<my-widget onerror=xss>") == "element"
    assert element_kind("not html") == "element"
    assert element_kind("") == "element"
