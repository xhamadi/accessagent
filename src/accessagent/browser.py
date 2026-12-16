"""Playwright browser launch and the SSRF request guard.

Every browser launch goes through :func:`launch_browser` so the channel (bundled Chromium or an
installed browser such as Edge) is always taken from settings.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from urllib.parse import urljoin

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error,
    Page,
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
# Audio and video are not needed for the audit and can be very large.
SKIPPED_RESOURCE_TYPES = {"media"}
MB = 1024 * 1024


def browser_args(settings: Settings) -> list[str]:
    """Chromium switches that shrink what a hostile page can do."""
    return [
        # No WebRTC traffic outside a proxy, i.e. none: STUN/TURN could probe internal hosts.
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--webrtc-ip-handling-policy=disable_non_proxied_udp",
        # Permission prompts (camera, location, notifications...) are denied without asking.
        "--deny-permission-prompts",
        f"--js-flags=--max-old-space-size={settings.browser_js_heap_mb}",
        "--disable-background-networking",
        "--disable-sync",
        "--no-first-run",
        "--no-default-browser-check",
    ]


class BrowserLaunchError(RuntimeError):
    """The configured browser could not be started."""


async def launch_browser(playwright: Playwright, settings: Settings) -> Browser:
    """Launch Chromium-family browser using ``settings.browser_channel``."""
    channel = settings.browser_channel
    try:
        return await playwright.chromium.launch(
            channel=channel,
            headless=settings.headless,
            args=browser_args(settings),
        )
    except Error as exc:
        name = channel or "bundled Chromium"
        hint = (
            "Run `python -m playwright install chromium`, or use an installed browser with "
            "BROWSER_CHANNEL=msedge in .env (or --browser-channel msedge)."
            if channel is None
            else f"Is {channel!r} installed? Leave BROWSER_CHANNEL empty to use bundled Chromium."
        )
        raise BrowserLaunchError(f"Could not launch {name}. {hint}\n{exc.message}") from exc


# Runs before any page script, in every frame. WebRTC traffic (STUN, TURN over UDP *and*
# TCP) does not go through request routing, so the SSRF guard cannot see it; the launch
# flags only stop UDP. Scanning never needs WebRTC, so remove it from the page entirely.
NO_WEBRTC_JS = """(() => {
  // Constructors are replaced, not wrapped: the page never gets a reference to the originals.
  const names = ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel',
                 'RTCSessionDescription', 'RTCIceCandidate'];
  const strip = (w) => {
    try {
      for (const n of names) {
        if (n in w) Object.defineProperty(w, n, { value: undefined, configurable: true });
      }
      // Popups are closed by the guard, but window.open hands back the window at once.
      Object.defineProperty(w, 'open', { value: () => null, configurable: true });
    } catch (e) { /* cross-origin window: its own init script handles it */ }
    return w;
  };
  strip(window);
  // A new iframe's window exists before its init script runs; strip it on first access.
  for (const proto of [HTMLIFrameElement.prototype, HTMLFrameElement.prototype,
                       HTMLObjectElement.prototype]) {
    for (const prop of ['contentWindow', 'contentDocument']) {
      const d = Object.getOwnPropertyDescriptor(proto, prop);
      if (!d || !d.get) continue;
      Object.defineProperty(proto, prop, { configurable: false, enumerable: d.enumerable,
        get() {
          const v = d.get.call(this);
          if (v) strip(prop === 'contentWindow' ? v : v.defaultView || {});
          return v;
        } });
    }
  }
})();"""


async def new_context(browser: Browser, settings: Settings) -> BrowserContext:
    """Create a context with a viewport, an identifying user agent and no service workers."""
    probe = await browser.new_page()
    default_ua = await probe.evaluate("navigator.userAgent")
    await probe.context.close()
    context = await browser.new_context(
        viewport={"width": settings.viewport_width, "height": settings.viewport_height},
        user_agent=f"{default_ua} {settings.user_agent}",
        # Service workers would bypass request routing (and with it the SSRF guard).
        service_workers="block",
        # Lets us inject axe-core on pages with a strict Content-Security-Policy.
        bypass_csp=True,
        # Downloads are cancelled; nothing from a scanned site is written to disk.
        accept_downloads=False,
        permissions=[],
    )
    await context.add_init_script(NO_WEBRTC_JS)
    return context


@dataclass
class GuardLimits:
    """Per-scan caps on what the scanned pages may load."""

    max_requests: int = 3000
    max_response_bytes: int = 15 * MB
    max_total_bytes: int = 200 * MB

    @classmethod
    def from_settings(cls, settings: Settings) -> GuardLimits:
        return cls(
            max_requests=settings.max_requests_per_scan,
            max_response_bytes=int(settings.max_response_mb * MB),
            max_total_bytes=int(settings.max_scan_mb * MB),
        )


@dataclass
class GuardStats:
    requests: int = 0
    bytes: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1


SKIP_LABELS = {
    "media": "audio/video requests skipped",
    "download": "downloads cancelled",
    "too_large": "responses over the size limit aborted",
    "request_limit": "requests over the per-scan limit aborted",
    "byte_limit": "requests over the per-scan download limit aborted",
    "popup": "popup windows closed",
}


class RequestGuard:
    """Blocks browser requests to unsafe URLs, including every hop of a redirect chain.

    Each http(s) request is fetched by Playwright with redirects disabled. If the response is
    a redirect, its target is checked before the browser is allowed to follow it; the browser's
    follow-up request is routed through this guard again. The guard also enforces the per-scan
    limits (number of requests, response size, total download), cancels downloads and closes
    popup windows.
    """

    def __init__(
        self, checker: UrlSafetyChecker, timeout_ms: float, limits: GuardLimits | None = None
    ) -> None:
        self.checker = checker
        self.timeout_ms = timeout_ms
        self.limits = limits or GuardLimits()
        self.blocked: list[str] = []
        self.stats = GuardStats()

    async def install(self, context: BrowserContext) -> None:
        await context.route("**/*", self._handle)
        # WebSockets are not part of HTTP routing; without this they would bypass the check.
        await context.route_web_socket("**/*", self._handle_websocket)
        context.on("page", self._close_popup)

    def notes(self) -> list[str]:
        """Human-readable summary of what the limits stopped, for the scan result."""
        return [
            f"Browser sandbox: {count} {SKIP_LABELS.get(reason, reason)}."
            for reason, count in sorted(self.stats.skipped.items())
        ]

    async def _close_popup(self, page: Page) -> None:
        if await page.opener() is None:
            return  # one of our own pages
        logger.info("Closed popup window %s", page.url)
        self.stats.skip("popup")
        await page.close()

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
        stats, limits = self.stats, self.limits
        if route.request.resource_type in SKIPPED_RESOURCE_TYPES:
            stats.skip("media")
            await route.abort("blockedbyclient")
            return
        stats.requests += 1
        if stats.requests > limits.max_requests:
            stats.skip("request_limit")
            await route.abort("blockedbyclient")
            return
        if stats.bytes > limits.max_total_bytes:
            stats.skip("byte_limit")
            await route.abort("blockedbyclient")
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
        if response.headers.get("content-disposition", "").lower().startswith("attachment"):
            stats.skip("download")
            await route.abort("blockedbyclient")
            return
        try:
            size = len(await response.body())
        except Error:
            size = 0
        stats.bytes += size
        if size > limits.max_response_bytes:
            stats.skip("too_large")
            await route.abort("blockedbyclient")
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
