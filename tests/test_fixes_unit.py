"""Fix agent building blocks without a browser: contrast math, rules, sanitising, dedup."""

from __future__ import annotations

import pytest

from accessagent.agents.contrast import (
    adjust_foreground,
    contrast_ratio,
    parse_css_color,
    required_ratio,
)
from accessagent.agents.fix_agent import (
    AttributeValue,
    ProposedFix,
    build_llm_fix,
    describe_ops,
    prioritize,
)
from accessagent.agents.fix_rules import guess_language, rule_fix
from accessagent.models import Issue, PatchOp, Severity
from accessagent.report.dedup import merge_duplicates


def make_issue(rule_id: str = "label", selector: str = "#email", **update) -> Issue:
    data = {
        "id": Issue.make_id(rule_id, selector, str(update)),
        "page_url": "https://shop.test/",
        "rule_id": rule_id,
        "wcag_criteria": ["4.1.2"],
        "wcag_level": "A",
        "severity": Severity.CRITICAL,
        "selector": selector,
        "html_snippet": "<input id=email>",
        "title": "t",
        "description": "d",
        "source": "axe",
    }
    data.update(update)
    return Issue(**data)


def element(**data) -> dict:
    return {"found": True, "tag": "input", "attrs": {}, "text": "", **data}


# --- contrast ----------------------------------------------------------------------------------


def test_contrast_ratio_known_values() -> None:
    assert contrast_ratio((0, 0, 0), (255, 255, 255)) == pytest.approx(21.0)
    assert contrast_ratio((119, 119, 119), (255, 255, 255)) == pytest.approx(4.48, abs=0.01)


def test_parse_css_color() -> None:
    assert parse_css_color("rgba(10, 20, 30, 0.5)") == (10, 20, 30)
    assert parse_css_color("rgb(1 2 3)") == (1, 2, 3)
    assert parse_css_color("transparent") is None


def test_adjust_foreground_meets_target_with_small_change() -> None:
    fg, bg = (170, 170, 170), (255, 255, 255)
    new = adjust_foreground(fg, bg, 4.5)
    assert contrast_ratio(new, bg) >= 4.5
    assert new[0] > 100  # still a grey, not black


def test_large_text_needs_3_to_1() -> None:
    assert required_ratio(24, 400) == 3.0
    assert required_ratio(19, 700) == 3.0
    assert required_ratio(16, 700) == 4.5


# --- rules -------------------------------------------------------------------------------------


def test_guess_language() -> None:
    assert guess_language("Vítejte v našem obchodě, je to pro vás a pro rodinu") == "cs"
    assert guess_language("Welcome to the shop and enjoy our apples") == "en"
    assert guess_language("") == "en"


def test_label_rule_uses_placeholder_and_visible_label() -> None:
    issue = make_issue()
    fix = rule_fix(issue, element(attrs={"id": "email", "placeholder": "Your email"}), {})
    assert fix is not None
    assert fix.ops[0].op == "insert_html"
    assert fix.ops[0].html == '<label for="email">Your email</label> '


def test_label_rule_escapes_page_text() -> None:
    issue = make_issue()
    fix = rule_fix(issue, element(attrs={"id": 'x"><script>', "placeholder": "<b>hi</b>"}), {})
    assert fix is not None
    assert "<script>" not in (fix.ops[0].html or "")
    assert "&lt;b&gt;hi&lt;/b&gt;" in (fix.ops[0].html or "")


def test_label_rule_without_any_hint_needs_llm() -> None:
    assert rule_fix(make_issue(), element(), {}) is None


def test_contrast_rule_produces_css() -> None:
    issue = make_issue("color-contrast", "p.note")
    el = element(tag="p", color="rgb(170, 170, 170)", background="rgb(255, 255, 255)")
    fix = rule_fix(issue, el, {})
    assert fix is not None
    assert fix.ops[0].css.startswith("p.note { color: #")


def test_trap_rule_is_advice_only() -> None:
    fix = rule_fix(make_issue("keyboard-trap", "#a", source="keyboard"), element(), {})
    assert fix is not None
    assert fix.ops == []
    assert fix.advice_code


def test_unknown_rule_needs_llm() -> None:
    assert rule_fix(make_issue("aria-roles"), element(), {}) is None


# --- LLM proposals are sanitised ----------------------------------------------------------------


def test_llm_fix_only_uses_allowed_attributes_and_plain_text() -> None:
    issue = make_issue("image-alt", "img", source="axe")
    proposal = ProposedFix(
        ref="i1",
        can_fix=True,
        attributes=[
            AttributeValue(name="alt", value="A red\napple <script>alert(1)</script>"),
            AttributeValue(name="onerror", value="alert(1)"),
            AttributeValue(name="aria-hidden", value="true"),
        ],
        explanation="x",
    )
    fix = build_llm_fix(issue, element(tag="img", attrs={"src": "a.jpg"}), proposal)
    assert fix is not None
    assert fix.method == "llm"
    attrs = fix.patch[0].attributes
    assert set(attrs) == {"alt"}
    assert "\n" not in attrs["alt"]
    assert "<script>" not in fix.fix_code  # rendered escaped
    assert "&lt;script&gt;" in fix.fix_code


def test_llm_text_for_element_with_children_becomes_aria_label() -> None:
    issue = make_issue("link-name", "a.logo")
    proposal = ProposedFix(ref="i1", can_fix=True, text="Home page")
    fix = build_llm_fix(issue, element(tag="a", has_element_children=True), proposal)
    assert fix is not None
    assert fix.patch[0].op == "set_attributes"
    assert fix.patch[0].attributes == {"aria-label": "Home page"}


def test_llm_fix_with_nothing_usable_is_dropped() -> None:
    proposal = ProposedFix(ref="i1", can_fix=True, attributes=[AttributeValue(name="x", value="y")])
    assert build_llm_fix(make_issue(), element(), proposal) is None


def test_describe_ops_shows_before_and_after() -> None:
    el = element(tag="button", attrs={"type": "button", "tabindex": "-1"}, text="Save")
    ops = [PatchOp(op="set_attributes", selector="b", attributes={"tabindex": None})]
    before, after = describe_ops(el, ops)
    assert before == '<button type="button" tabindex="-1">Save</button>'
    assert after == '<button type="button">Save</button>'


def test_prioritize_limits_distinct_markup_but_keeps_template_copies() -> None:
    shared = [make_issue("region", "header", page_url=f"https://shop.test/{n}") for n in range(3)]
    minor = make_issue("label", "#x", severity=Severity.MINOR)
    picked = prioritize([minor, *shared], limit=1)
    assert minor not in picked
    assert len(picked) == 3


# --- dedup -------------------------------------------------------------------------------------


def test_merge_duplicates_across_agents() -> None:
    axe = make_issue("link-name", "a.more", wcag_criteria=["2.4.4"], severity=Severity.SERIOUS)
    vision = make_issue(
        "vision-link-purpose",
        "a.more",
        wcag_criteria=["2.4.4"],
        source="vision",
        severity=Severity.MODERATE,
    )
    other_rule = make_issue(
        "aria-label", "a.more", wcag_criteria=["2.4.4"], severity=Severity.MINOR
    )
    merged, count = merge_duplicates([axe, vision, other_rule])
    assert count == 1
    assert [i.rule_id for i in merged] == ["link-name", "aria-label"]
    assert merged[0].also_found_by == ["vision"]


def test_merge_keeps_different_elements() -> None:
    issues = [make_issue(selector="#a"), make_issue(selector="#b")]
    assert merge_duplicates(issues) == (issues, 0)
