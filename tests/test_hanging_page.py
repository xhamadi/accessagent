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
