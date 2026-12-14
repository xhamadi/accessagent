"""Unit tests for turning raw axe-core output into Issue objects (no browser)."""

from __future__ import annotations

from accessagent.agents.rule_auditor import (
    WCAG_TAGS,
    axe_source,
    axe_version,
    violations_to_issues,
    wcag_criteria_from_tags,
    wcag_level_from_tags,
)
from accessagent.models import Severity

SAMPLE_VIOLATIONS = [
    {
        "id": "image-alt",
        "impact": "critical",
        "tags": ["cat.text-alternatives", "wcag2a", "wcag111", "section508"],
        "description": "Ensure <img> elements have alternative text",
        "help": "Images must have alternative text",
        "helpUrl": "https://dequeuniversity.com/rules/axe/4.14/image-alt",
        "nodes": [
            {
                "impact": "critical",
                "html": '<img src="a.png">',
                "target": ["main > img:nth-child(2)"],
                "failureSummary": "Fix any of the following: ...",
            },
            {
                "impact": "critical",
                "html": '<img src="b.png">',
                "target": [["#frame"], ["img"]],
                "failureSummary": None,
            },
        ],
    },
    {
        "id": "target-size",
        "impact": None,
        "tags": ["wcag22aa", "wcag258"],
        "description": "Touch targets are large enough",
        "help": "All touch targets must be 24px large",
        "nodes": [{"html": "<a>x</a>", "target": ["a"]}],
    },
]


def test_tag_parsing() -> None:
    assert wcag_criteria_from_tags(["wcag2aa", "wcag143", "wcag1410", "wcag2411"]) == [
        "1.4.3",
        "1.4.10",
        "2.4.11",
    ]
    assert wcag_level_from_tags(["wcag2a", "wcag111"]) == "A"
    assert wcag_level_from_tags(["wcag21aa"]) == "AA"
    assert wcag_level_from_tags(["best-practice"]) is None


def test_violations_become_one_issue_per_element() -> None:
    issues = violations_to_issues("https://example.com/", SAMPLE_VIOLATIONS)
    assert len(issues) == 3

    first, framed, target = issues
    assert first.rule_id == "image-alt"
    assert first.source == "axe"
    assert first.wcag_criteria == ["1.1.1"]
    assert first.wcag_criterion == "1.1.1"
    assert first.wcag_level == "A"
    assert first.severity is Severity.CRITICAL
    assert first.selector == "main > img:nth-child(2)"
    assert first.html_snippet == '<img src="a.png">'
    assert first.page_url == "https://example.com/"
    assert first.help_url and first.description and first.title

    assert framed.selector == "#frame >>> img"
    assert target.severity is Severity.MODERATE  # missing impact falls back to moderate
    assert target.wcag_level == "AA"
    assert len({i.id for i in issues}) == 3


def test_issue_ids_are_stable() -> None:
    a = violations_to_issues("https://example.com/", SAMPLE_VIOLATIONS)
    b = violations_to_issues("https://example.com/", SAMPLE_VIOLATIONS)
    assert [i.id for i in a] == [i.id for i in b]


def test_bundled_axe_is_available() -> None:
    assert "axe" in axe_source()[:200]
    assert axe_version() is not None
    assert "wcag22aa" in WCAG_TAGS
