"""A scanned page cannot fake AccessAgent's results (security review finding 3).

Our scripts run in an isolated JavaScript world: the page's own ``window.axe``,
``window.__accessagentKb`` and tampered built-ins are invisible to them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from playwright.async_api import BrowserContext, async_playwright

from accessagent.agents.keyboard_agent import KeyboardAgent
from accessagent.agents.rule_auditor import audit_page, inject_axe
from accessagent.agents.verifier import _AXE_RECHECK_JS
from accessagent.browser import launch_browser, new_context
from accessagent.config import Settings
from accessagent.isolated_world import PageScriptError, page_eval
from conftest import SiteServer

pytestmark = pytest.mark.browser


@pytest.fixture
async def context(test_settings: Settings) -> AsyncIterator[BrowserContext]:
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, test_settings)
        try:
            yield await new_context(browser, test_settings)
        finally:
            await browser.close()


async def test_page_defined_axe_is_ignored(context: BrowserContext, site_server: SiteServer):
    url = site_server.url("/fake_results.html")
    page = await context.new_page()
    await page.goto(url)
    result = await audit_page(page, url)
    assert {"image-alt", "link-name"} <= {i.rule_id for i in result.issues}
    # The verifier's re-check uses the same isolated axe-core, so it cannot be faked either.
    await inject_axe(page)
    counts = await page_eval(page, _AXE_RECHECK_JS, ["image-alt", "#photo"])
    assert counts["violations"] == 1


async def test_page_defined_keyboard_probe_is_ignored(
    context: BrowserContext, site_server: SiteServer
) -> None:
    url = site_server.url("/fake_results.html")
    page = await context.new_page()
    await page.goto(url)
    result = await KeyboardAgent(max_presses=20).audit(page, url)
    assert result.focus_order  # the real probe saw the link and the button


async def test_isolated_world_survives_navigation_and_reports_errors(
    context: BrowserContext, site_server: SiteServer
) -> None:
    page = await context.new_page()
    await page.goto(site_server.url("/fake_results.html"))
    assert await page_eval(page, "() => typeof window.axe") == "undefined"
    assert await page_eval(page, "() => [1].concat([2]).length") == 2
    assert await page.evaluate("() => typeof window.axe") == "object"  # the page's own world
    await page.goto(site_server.url("/about.html"))
    assert await page_eval(page, "(a, b) => a + b", 2, 3) == 5
    with pytest.raises(PageScriptError):
        await page_eval(page, "() => { throw new Error('boom'); }")
