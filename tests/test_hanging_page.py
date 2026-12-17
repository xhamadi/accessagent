"""A page that blocks its main thread cannot hold the scan worker (security review finding 6)."""

from __future__ import annotations

import asyncio
import time

import pytest

from accessagent.scanner import run_scan
from conftest import SiteServer, make_test_settings

pytestmark = pytest.mark.browser


async def test_hanging_page_does_not_stall_the_scan(site_server: SiteServer) -> None:
    settings = make_test_settings().model_copy(
        update={"max_pages_per_scan": 1, "page_timeout_seconds": 3.0, "scan_timeout_seconds": 20.0}
    )
    started = time.monotonic()
    # Before the fix, every later page call waited for ever (fix and verify had no timeout).
    result = await asyncio.wait_for(
        run_scan(site_server.url("/hang.html"), settings, fix=True), timeout=150
    )
    elapsed = time.monotonic() - started
    assert result.pages
    assert any("timed out" in note for note in result.notes), result.notes
    # crawl/audit and fix/verify each get scan_timeout_seconds, plus one script timeout each.
    assert elapsed < 2 * settings.scan_timeout_seconds + 30, elapsed


async def test_page_script_timeout_marks_the_page_hung(site_server: SiteServer) -> None:
    from playwright.async_api import async_playwright

    from accessagent.browser import launch_browser, new_context
    from accessagent.isolated_world import PageHungError, page_eval

    settings = make_test_settings()
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, settings)
        try:
            context = await new_context(browser, settings)
            page = await context.new_page()
            await page.goto(site_server.url("/about.html"))
            await page.evaluate("() => setTimeout(() => { for (;;) {} }, 50)")
            await asyncio.sleep(0.3)
            started = time.monotonic()
            with pytest.raises(PageHungError):
                await page_eval(page, "() => document.title", limit_seconds=1.0)
            with pytest.raises(PageHungError):  # later calls fail at once
                await page_eval(page, "() => 1")
            assert time.monotonic() - started < 5
        finally:
            await browser.close()


async def test_keyboard_walk_stops_on_a_page_that_freezes_on_focus(site_server: SiteServer) -> None:
    """Regression (re-check N2): key presses had no timeout, so the walk waited for ever."""
    from playwright.async_api import async_playwright

    from accessagent.agents.keyboard_agent import KeyboardAgent
    from accessagent.browser import launch_browser, new_context
    from accessagent.isolated_world import PageHungError, script_timeout

    settings = make_test_settings()
    token = script_timeout.set(2.0)
    try:
        async with async_playwright() as playwright:
            browser = await launch_browser(playwright, settings)
            try:
                context = await new_context(browser, settings)
                page = await context.new_page()
                url = site_server.url("/focus_hang.html")
                await page.goto(url)
                started = time.monotonic()
                with pytest.raises(PageHungError):
                    await asyncio.wait_for(KeyboardAgent(max_presses=50).audit(page, url), 60)
                assert time.monotonic() - started < 15
            finally:
                await browser.close()
    finally:
        script_timeout.reset(token)


async def test_verify_stops_at_the_stage_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression (re-check N2): a page re-test is bounded by the fix/verify deadline."""
    from accessagent.agents.verifier import Verifier
    from accessagent.models import Fix, Issue

    async def hang(self, *args) -> None:
        await asyncio.sleep(3600)

    monkeypatch.setattr(Verifier, "_verify_page", hang)
    issue = Issue(
        id="i1",
        page_url="https://example.com/",
        rule_id="keyboard-focus-not-visible",
        wcag_criteria=["2.4.7"],
        severity="serious",
        selector="#a",
        html_snippet='<a id="a">x</a>',
        title="Focus not visible",
        description="",
        source="keyboard",
    )
    fix = Fix(
        id="f1",
        issue_id="i1",
        page_url="https://example.com/",
        rule_id=issue.rule_id,
        wcag_criterion="2.4.7",
        method="rule",
        before_code="",
        fix_code="",
        explanation="",
    )
    verifier = Verifier.__new__(Verifier)
    verifier.emit = lambda _event: None
    started = time.monotonic()
    await verifier.verify([fix], [issue], deadline=time.monotonic() + 1)
    assert time.monotonic() - started < 5
    assert fix.status == "unverifiable"
