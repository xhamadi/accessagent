"""SSRF from inside a scanned page: every request the browser makes passes the URL check."""

from __future__ import annotations

import pytest

from accessagent.scanner import run_scan
from conftest import SiteServer, make_test_settings

pytestmark = pytest.mark.browser


async def test_every_internal_request_from_the_page_is_blocked(site_server: SiteServer) -> None:
    settings = make_test_settings().model_copy(
        update={"max_pages_per_scan": 1, "keyboard_enabled": False}
    )
    result = await run_scan(site_server.url("/ssrf.html"), settings)
    assert result.pages and result.pages[0].error is None
    blocked = " ".join(result.blocked_requests)
    expected = {
        "10.255.255.1": "image",
        "169.254.169.254": "iframe (cloud metadata)",
        "[fc00::1]": "stylesheet (IPv6 unique local)",
        "192.168.0.1": "fetch()",
        "10.255.255.6": "fetch() with a hex IP",
        "10.255.255.2": "WebSocket",
        "10.255.255.4": "sendBeacon",
        "10.255.255.5": "EventSource",
        "10.255.255.7": "fetch() in a Worker",
    }
    missing = [f"{what} ({host})" for host, what in expected.items() if host not in blocked]
    assert not missing, f"not blocked: {missing}; blocked: {result.blocked_requests}"


async def test_local_files_never_load_in_a_frame(site_server: SiteServer) -> None:
    """Chrome refuses file:// from web pages; the guard also blocks any non-http scheme."""
    from playwright.async_api import async_playwright

    from accessagent.browser import RequestGuard, launch_browser, new_context
    from accessagent.crawler.url_safety import UrlSafetyChecker

    settings = make_test_settings()
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, settings)
        try:
            context = await new_context(browser, settings)
            guard = RequestGuard(UrlSafetyChecker(allow_localhost=True), timeout_ms=10_000)
            await guard.install(context)
            page = await context.new_page()
            await page.goto(site_server.url("/ssrf.html"), wait_until="load")
            urls = [frame.url for frame in page.frames]
            assert not [u for u in urls if u.startswith("file:")], urls
            readable = await page.evaluate(
                "() => { try { return document.querySelectorAll('iframe')[1]"
                ".contentDocument.body.innerText; } catch (e) { return null; } }"
            )
            assert not readable  # nothing from the local file reached the page
        finally:
            await browser.close()
