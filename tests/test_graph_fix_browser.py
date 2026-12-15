"""The LangGraph scan with fix agent + verifier on the fixture site (fake LLM)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from playwright.async_api import BrowserContext, async_playwright

from accessagent.agents.graph import SCAN_GRAPH
from accessagent.agents.keyboard_agent import KeyboardAgent
from accessagent.agents.verifier import Verifier
from accessagent.browser import launch_browser, new_context
from accessagent.config import Settings
from accessagent.models import Fix, Issue, PatchOp, ScanResult, Severity
from accessagent.scanner import run_scan
from conftest import SiteServer, make_test_settings
from fakes import FakeProvider

pytestmark = pytest.mark.browser


def statuses(result: ScanResult) -> dict[tuple[str, str], str]:
    issues = {i.id: i for i in result.issues}
    return {
        (issues[f.issue_id].page_url.rsplit("/", 1)[-1], f.rule_id): f.status for f in result.fixes
    }


@pytest.fixture(scope="module")
def fixed_scan() -> tuple[ScanResult, list[dict]]:
    """One scan of the whole fixture site with --fix and no LLM."""
    import asyncio

    from conftest import serve_site

    events: list[dict] = []
    settings = make_test_settings()
    with serve_site() as site:
        result = asyncio.run(run_scan(site.url("/"), settings, fix=True, on_event=events.append))
    return result, events


def test_graph_has_expected_nodes() -> None:
    nodes = set(SCAN_GRAPH.get_graph().nodes)
    assert {"crawl_audit", "merge", "fix", "verify", "report"} <= nodes


def test_fixes_are_verified_in_the_browser(fixed_scan) -> None:
    result, _ = fixed_scan
    got = statuses(result)
    assert got[("about.html", "color-contrast")] == "verified"
    assert got[("about.html", "html-has-lang")] == "verified"
    assert got[("contact.html", "label")] == "verified"
    assert got[("keyboard.html", "keyboard-focus-not-visible")] == "verified"
    assert got[("keyboard.html", "keyboard-unreachable")] == "verified"
    assert got[("", "keyboard-skip-link")] == "verified"
    assert got[("trap.html", "keyboard-trap")] == "unverifiable"
    assert "fix" in result.agents


def test_every_fix_has_criterion_code_and_status(fixed_scan) -> None:
    result, _ = fixed_scan
    assert result.fixes
    issue_ids = {i.id for i in result.issues}
    for fix in result.fixes:
        assert fix.issue_id in issue_ids
        assert fix.wcag_criterion
        assert fix.fix_code
        assert fix.explanation
        assert fix.status in {"verified", "failed", "unverifiable"}
        assert fix.verification_note


def test_issues_needing_an_llm_get_no_fix_without_one(fixed_scan) -> None:
    result, _ = fixed_scan
    fixed = {f.issue_id for f in result.fixes}
    unfixed = {i.rule_id for i in result.issues if i.id not in fixed}
    assert "image-alt" in unfixed  # what the image shows needs the vision model


def test_progress_events_cover_every_stage(fixed_scan) -> None:
    _, events = fixed_scan
    stages = [e["stage"] for e in events if e["type"] == "stage"]
    assert stages == ["crawl_audit", "merge", "fix", "verify", "report"]
    assert events[0]["type"] == "scan_started"
    assert events[-1]["type"] == "scan_finished"
    assert any(e["type"] == "page_done" for e in events)


async def test_scan_without_fix_skips_fix_nodes(site_server: SiteServer) -> None:
    events: list[dict] = []
    settings = make_test_settings().model_copy(update={"max_pages_per_scan": 1})
    result = await run_scan(site_server.url("/about.html"), settings, on_event=events.append)
    stages = [e["stage"] for e in events if e["type"] == "stage"]
    assert stages == ["crawl_audit", "merge", "report"]
    assert result.fixes == []


async def test_llm_fixes_are_verified_by_vision_recheck(site_server: SiteServer) -> None:
    settings = make_test_settings().model_copy(
        update={"llm_enabled": True, "max_pages_per_scan": 1, "keyboard_enabled": False}
    )
    provider = FakeProvider()
    result = await run_scan(
        site_server.url("/gallery.html"), settings, llm_provider=provider, fix=True
    )
    got = statuses(result)
    assert got[("gallery.html", "vision-alt-text")] == "verified"
    assert got[("gallery.html", "vision-link-purpose")] == "verified"
    assert got[("gallery.html", "vision-text-contrast")] == "verified"
    methods = {f.rule_id: f.method for f in result.fixes}
    assert methods["vision-alt-text"] == "llm"
    assert methods["vision-text-contrast"] == "rule"
    link_fix = next(f for f in result.fixes if f.rule_id == "vision-link-purpose")
    assert "Read how we grow our apples" in link_fix.fix_code
    # issue prompts mark page content as untrusted data
    fix_prompts = [r for r in provider.requests if "<issues>" in r.prompt]
    assert fix_prompts
    assert "untrusted" in (fix_prompts[0].system or "")


# --- verifier negative cases -------------------------------------------------------------------


@pytest.fixture
async def context(test_settings: Settings) -> AsyncIterator[BrowserContext]:
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, test_settings)
        try:
            yield await new_context(browser, test_settings)
        finally:
            await browser.close()


def _issue(page_url: str, rule_id: str, selector: str, source: str = "axe") -> Issue:
    return Issue(
        id=Issue.make_id(page_url, rule_id, selector),
        page_url=page_url,
        rule_id=rule_id,
        wcag_criteria=["4.1.2"],
        severity=Severity.CRITICAL,
        selector=selector,
        html_snippet="",
        title="t",
        description="d",
        source=source,  # type: ignore[arg-type]
    )


def _fix(issue: Issue, ops: list[PatchOp]) -> Fix:
    return Fix(
        id=Issue.make_id("fix", issue.id),
        issue_id=issue.id,
        page_url=issue.page_url,
        rule_id=issue.rule_id,
        wcag_criterion="4.1.2",
        method="rule",
        before_code="",
        fix_code="x",
        explanation="x",
        patch=ops,
    )


async def test_wrong_fix_is_marked_failed(context: BrowserContext, site_server: SiteServer) -> None:
    url = site_server.url("/contact.html")
    issue = _issue(url, "button-name", "button")
    useless = _fix(
        issue, [PatchOp(op="set_attributes", selector="button", attributes={"class": "x"})]
    )
    verifier = Verifier(context, page_timeout_seconds=15, keyboard=None, vision=None)
    await verifier.verify([useless], [issue])
    assert useless.status == "failed"


async def test_fix_for_missing_element_is_unverifiable(
    context: BrowserContext, site_server: SiteServer
) -> None:
    url = site_server.url("/contact.html")
    issue = _issue(url, "button-name", "#does-not-exist")
    fix = _fix(issue, [PatchOp(op="set_attributes", selector="#does-not-exist", attributes={})])
    await Verifier(context, page_timeout_seconds=15, keyboard=None, vision=None).verify(
        [fix], [issue]
    )
    assert fix.status == "unverifiable"


async def test_correct_fix_is_verified(context: BrowserContext, site_server: SiteServer) -> None:
    url = site_server.url("/contact.html")
    issue = _issue(url, "button-name", "button")
    fix = _fix(
        issue, [PatchOp(op="set_attributes", selector="button", attributes={"aria-label": "Send"})]
    )
    await Verifier(
        context, page_timeout_seconds=15, keyboard=KeyboardAgent(100), vision=None
    ).verify([fix], [issue])
    assert fix.status == "verified"


async def test_offscreen_focus_gets_its_own_rule_and_a_working_fix(site_server) -> None:
    """Regression: an outline cannot fix a link that is off screen when focused (real sites)."""
    settings = make_test_settings().model_copy(update={"max_pages_per_scan": 1})
    result = await run_scan(site_server.url("/offscreen.html"), settings, fix=True)
    offscreen = [i for i in result.issues if i.rule_id == "keyboard-focus-offscreen"]
    assert len(offscreen) == 1
    assert "outside the visible area" in offscreen[0].description
    fix = next(f for f in result.fixes if f.issue_id == offscreen[0].id)
    assert fix.status == "verified", fix.verification_note
    assert "position: fixed" in fix.fix_code


async def test_start_page_redirected_off_site_is_recorded(site_server) -> None:
    """Regression: a start page that redirects to another host left no trace in the result."""
    settings = make_test_settings().model_copy(update={"max_pages_per_scan": 1})
    result = await run_scan(site_server.url("/redirect-offsite"), settings)
    skipped = [s for s in result.skipped if s.reason == "off_site"]
    assert len(skipped) == 1
    assert "localhost" in (skipped[0].detail or "")
