"""Benchmark evaluation: ground-truth integrity and the matching / scoring rules."""

from __future__ import annotations

import re
from pathlib import Path

from accessagent.evaluation import (
    Bug,
    GroundTruth,
    axe_only,
    issue_matches,
    load_ground_truth,
    page_name,
    score,
)
from accessagent.models import Issue, Severity

SITE = Path(__file__).resolve().parent.parent / "benchmark" / "site"


def make_issue(n: int, page: str, criteria: list[str], rule: str = "r", **update) -> Issue:
    data = {
        "id": f"i{n}",
        "page_url": f"http://127.0.0.1:9/{page}",
        "rule_id": rule,
        "wcag_criteria": criteria,
        "severity": Severity.SERIOUS,
        "selector": "x",
        "html_snippet": "<x>",
        "title": "t",
        "description": "d",
        "source": "axe",
    }
    return Issue(**(data | update))


BUG = Bug(id="b1", page="a.html", criteria=["1.1.1"], expected="axe", rules=["image-alt"],
          description="d")  # fmt: skip
PAGE_BUG = Bug(id="b2", page="a.html", criteria=["3.1.1"], expected="axe", page_level=True,
               description="d")  # fmt: skip


def test_ground_truth_matches_the_site() -> None:
    truth = load_ground_truth(SITE / "ground_truth.json")
    ids = [b.id for b in truth.bugs]
    assert 40 <= len(ids) <= 50
    assert len(set(ids)) == len(ids)
    kinds = {b.expected for b in truth.bugs}
    assert {"axe", "vision", "keyboard"} <= kinds
    for bug in truth.bugs:
        html = (SITE / bug.page).read_text(encoding="utf-8")
        markers = {t for v in re.findall(r'data-gt="([^"]+)"', html) for t in v.split()}
        if not bug.page_level:
            assert bug.id in markers, f"{bug.id} is not marked on {bug.page}"


def test_page_name() -> None:
    assert page_name("http://h:1/") == "index.html"
    assert page_name("http://h:1/news.html?x=1#y") == "news.html"


def test_issue_matches_needs_page_element_and_criterion() -> None:
    hit = make_issue(1, "a.html", ["1.1.1"])
    assert issue_matches(hit, BUG, ["b1"])
    assert not issue_matches(hit, BUG, ["b9"])  # other element
    assert not issue_matches(make_issue(2, "b.html", ["1.1.1"]), BUG, ["b1"])  # other page
    assert not issue_matches(make_issue(3, "a.html", ["2.4.4"]), BUG, ["b1"])  # other criterion
    assert issue_matches(make_issue(4, "a.html", [], rule="image-alt"), BUG, ["b1"])  # by rule
    assert issue_matches(make_issue(5, "a.html", ["3.1.1"]), PAGE_BUG, [])  # page level


def test_score_precision_recall_and_axe_only() -> None:
    truth = GroundTruth(bugs=[BUG, PAGE_BUG])
    issues = [
        make_issue(1, "a.html", ["1.1.1"]),
        make_issue(2, "a.html", ["1.1.1"], source="vision", also_found_by=["axe"]),
        make_issue(3, "a.html", ["2.4.7"], source="keyboard"),
    ]
    markers = {"i1": ["b1"], "i2": ["b1"], "i3": []}
    full = score("full", issues, truth, markers)
    assert (full.issues_reported, full.issues_matched, full.bugs_found) == (3, 2, 1)
    assert full.precision == 0.667
    assert full.recall == 0.5
    assert full.f1 == 0.571
    assert full.missed == ["b2"]
    assert full.recall_by_expected == {"axe": "1/2"}
    assert [u["rule_id"] for u in full.unmatched] == ["r"]
    assert [i.id for i in axe_only(issues)] == ["i1", "i2"]
    assert score("none", [], truth, {}).precision is None


def test_sites_file_is_valid_and_diverse() -> None:
    from accessagent.evaluation import parse_sites

    sites = parse_sites((SITE.parent / "sites.txt").read_text(encoding="utf-8"))
    assert len(sites) == 25
    assert len({s.url for s in sites}) == 25
    assert {"government", "e-commerce", "news", "education", "ngo", "open-source"} <= {
        s.category for s in sites
    }


def test_parse_sites_rejects_bad_lines() -> None:
    import pytest

    from accessagent.evaluation import parse_sites

    assert parse_sites("# c\n\nnews https://a.test/  # x\n")[0].url == "https://a.test/"
    with pytest.raises(ValueError, match="line 1"):
        parse_sites("https://a.test/\n")
    with pytest.raises(ValueError, match="line 1"):
        parse_sites("news ftp://a.test/\n")


def test_aggregate_has_no_urls_and_skips_failed_sites() -> None:
    import json

    from accessagent.evaluation import SiteRun, aggregate

    runs = [
        SiteRun(category="news", url="https://secret-a.test/", mode="llm", pages_scanned=3,
                duration_seconds=40, axe_issues=10, all_issues=14, only_found_by_new_agents=4,
                fixes={"verified": 3, "failed": 1, "unverifiable": 1}, llm_calls=12),
        SiteRun(category="news", url="https://secret-b.test/", mode="llm", pages_scanned=2,
                duration_seconds=20, axe_issues=4, all_issues=4, llm_calls=6),
        SiteRun(category="ngo", url="https://secret-c.test/", mode="llm", pages_scanned=0,
                duration_seconds=0, error="UnsafeUrlError"),
    ]  # fmt: skip
    summary = aggregate(runs)
    assert "secret" not in json.dumps(summary)
    overall = summary["overall"]
    assert (overall["sites"], overall["sites_scanned"], overall["pages"]) == (3, 2, 5)
    assert overall["median_issues_axe_only"] == 7.0
    assert overall["median_issues_accessagent"] == 9.0
    assert overall["sites_with_extra_findings"] == 1
    assert overall["fix_verification_rate"] == 0.75
    assert overall["llm_calls"] == 18
    assert summary["by_category"]["ngo"]["sites_scanned"] == 0


def test_site_without_pages_records_why() -> None:
    from datetime import UTC, datetime

    from accessagent.evaluation import summarize_site
    from accessagent.models import Page, ScanResult, SkippedUrl

    now = datetime.now(UTC)
    base = {"scan_id": "s", "target_url": "https://a.test/", "started_at": now, "finished_at": now,
            "stop_reason": "completed", "max_pages": 3, "browser": "x"}  # fmt: skip
    robots = ScanResult(**base, skipped=[SkippedUrl(url="https://a.test/", reason="robots_txt")])
    assert summarize_site("ngo", robots).error == "robots.txt disallows crawling"
    slow = ScanResult(**base, pages=[Page(url="https://a.test/", error="timed out while loading")])
    assert summarize_site("ngo", slow).error == "start page timed out"
