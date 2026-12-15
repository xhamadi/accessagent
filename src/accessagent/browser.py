"""Playwright browser launch and the SSRF request guard.

Every browser launch goes through :func:`launch_browser` so the channel (bundled Chromium or an
installed browser such as Edge) is always taken from settings.
"""

from __future__ import annotations

import logging
from urllib.parse import urljoin

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error,
    Playwright,
    Route,
    WebSocketRoute,
)

from accessagent.config import Settings
from accessagent.crawler.url_safety import UnsafeUrlError, UrlSafetyChecker

logger = logging.getLogger(__name__)

# Requests that never leave the browser; everything else must be http(s) and pass the check.
LOCAL_SCHEMES = ("data:", "blob:", "about:")
WEBSOCKET_SCHEMES = {"ws": "http", "wss": "https"}


class BrowserLaunchError(RuntimeError):
    """The configured browser could not be started."""


async def launch_browser(playwright: Playwright, settings: Settings) -> Browser:
    """Launch Chromium-family browser using ``settings.browser_channel``."""
    channel = settings.browser_channel
    try:
        return await playwright.chromium.launch(channel=channel, headless=settings.headless)
    except Error as exc:
        name = channel or "bundled Chromium"
        hint = (
            "Run `python -m playwright install chromium`, or use an installed browser with "
            "BROWSER_CHANNEL=msedge in .env (or --browser-channel msedge)."
            if channel is None
            else f"Is {channel!r} installed? Leave BROWSER_CHANNEL empty to use bundled Chromium."
        )
        raise BrowserLaunchError(f"Could not launch {name}. {hint}\n{exc.message}") from exc


async def new_context(browser: Browser, settings: Settings) -> BrowserContext:
    """Create a context with a viewport, an identifying user agent and no service workers."""
    probe = await browser.new_page()
    default_ua = await probe.evaluate("navigator.userAgent")
    await probe.context.close()
    return await browser.new_context(
        viewport={"width": settings.viewport_width, "height": settings.viewport_height},
        user_agent=f"{default_ua} {settings.user_agent}",
        # Service workers would bypass request routing (and with it the SSRF guard).
        service_workers="block",
        # Lets us inject axe-core on pages with a strict Content-Security-Policy.
        bypass_csp=True,
    )


class RequestGuard:
    """Blocks browser requests to unsafe URLs, including every hop of a redirect chain.

    Each http(s) request is fetched by Playwright with redirects disabled. If the response is
    a redirect, its target is checked before the browser is allowed to follow it; the browser's
    follow-up request is routed through this guard again.
    """

    def __init__(self, checker: UrlSafetyChecker, timeout_ms: float) -> None:
        self.checker = checker
        self.timeout_ms = timeout_ms
        self.blocked: list[str] = []

    async def install(self, context: BrowserContext) -> None:
        await context.route("**/*", self._handle)
        # WebSockets are not part of HTTP routing; without this they would bypass the check.
        await context.route_web_socket("**/*", self._handle_websocket)

    async def _handle(self, route: Route) -> None:
        url = route.request.url
        if url.startswith(LOCAL_SCHEMES):
            await route.continue_()
            return
        if not url.startswith(("http://", "https://")):
            await self._block(route, url, "scheme is not allowed")
            return
        try:
            await self.checker.check_async(url)
        except UnsafeUrlError as exc:
            await self._block(route, url, str(exc))
            return
        try:
            response = await route.fetch(max_redirects=0, timeout=self.timeout_ms)
        except Error as exc:
            logger.debug("Request failed: %s (%s)", url, exc.message)
            await route.abort("failed")
            return
        if 300 <= response.status < 400:
            location = response.headers.get("location")
            if location:
                target = urljoin(url, location)
                try:
                    await self.checker.check_async(target)
                except UnsafeUrlError as exc:
                    await self._block(route, target, str(exc))
                    return
        await route.fulfill(response=response)

    async def _handle_websocket(self, ws: WebSocketRoute) -> None:
        url = ws.url
        scheme, _, rest = url.partition(":")
        http_scheme = WEBSOCKET_SCHEMES.get(scheme.lower())
        try:
            if http_scheme is None:
                raise UnsafeUrlError(f"scheme {scheme!r} is not allowed")
            await self.checker.check_async(f"{http_scheme}:{rest}")
        except UnsafeUrlError as exc:
            logger.info("Blocked WebSocket to %s: %s", url, exc)
            self.blocked.append(url)
            await ws.close(code=1008, reason="blocked by AccessAgent")
            return
        ws.connect_to_server()

    async def _block(self, route: Route, url: str, reason: str) -> None:
        logger.info("Blocked request to %s: %s", url, reason)
        self.blocked.append(url)
        await route.abort("blockedbyclient")
