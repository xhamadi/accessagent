"""Playwright browser launch and the SSRF request guard.

Every browser launch goes through :func:`launch_browser` so the channel (bundled Chromium or an
installed browser such as Edge) is always taken from settings.
"""

from __future__ import annotations

import asyncio
import logging
import zlib
from dataclasses import dataclass, field
from urllib.parse import urljoin

import httpx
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
# Requests the guard downloads at the same time (each holds at most one capped body).
MAX_IN_FLIGHT = 8
# Request headers the guard does not forward: hop-by-hop, set by httpx, or HTTP/2 pseudo.
_DROP_REQUEST_HEADERS = {
    "connection", "keep-alive", "proxy-connection", "transfer-encoding", "upgrade", "te",
    "trailer", "host", "content-length", "accept-encoding",
}  # fmt: skip
# Response headers that no longer apply: the guard has decoded and de-chunked the body.
_DROP_RESPONSE_HEADERS = {
    "connection", "keep-alive", "transfer-encoding", "content-encoding", "content-length",
}  # fmt: skip


class _Refused(Exception):
    """A response the guard will not pass to the browser (reason = a ``SKIP_LABELS`` key)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _RedirectBlocked(Exception):
    """A redirect to a URL the safety check refuses."""

    def __init__(self, target: str, reason: str) -> None:
        super().__init__(reason)
        self.target = target
        self.reason = reason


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
    "encoding": "responses with an unsupported or broken encoding aborted",
}


class _CappedDecoder:
    """Decodes a ``gzip`` or ``deflate`` body chunk by chunk, never producing more than asked.

    ``decode(raw, room)`` returns at most ``room + 1`` bytes, so the caller can tell that the
    body is over its cap without the rest of it ever being inflated.
    """

    def __init__(self, encoding: str) -> None:
        name = encoding.strip().lower()
        self._raw_deflate_tried = False
        if name in ("", "identity"):
            self._inflater = None
        elif name in ("gzip", "x-gzip"):
            self._inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif name == "deflate":
            self._inflater = zlib.decompressobj(zlib.MAX_WBITS)
        else:  # br, zstd, chained encodings: we never ask for them
            raise _Refused("encoding")

    def decode(self, raw: bytes, room: int) -> bytes:
        if self._inflater is None:
            return raw
        limit = max(room, 0) + 1
        try:
            return self._inflater.decompress(raw, limit)
        except zlib.error:
            # Some servers send raw deflate without the zlib header.
            if self._raw_deflate_tried or self._inflater.unused_data:
                raise _Refused("encoding") from None
            self._raw_deflate_tried = True
            self._inflater = zlib.decompressobj(-zlib.MAX_WBITS)
            try:
                return self._inflater.decompress(raw, limit)
            except zlib.error:
                raise _Refused("encoding") from None


def _response_headers(headers: httpx.Headers) -> dict[str, str]:
    """Headers for ``route.fulfill``: repeated headers joined, Set-Cookie kept one per line."""
    out: dict[str, str] = {}
    for name, value in headers.multi_items():
        key = name.lower()
        if key in _DROP_RESPONSE_HEADERS:
            continue
        if key in out:
            out[key] += ("\n" if key == "set-cookie" else ", ") + value
        else:
            out[key] = value
    return out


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
        # The guard downloads every response itself, streamed, so the size caps stop the
        # transfer (Playwright's ``route.fetch`` would buffer the whole body first).
        self._client = httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(timeout_ms / 1000),
        )
        self._in_flight = asyncio.Semaphore(MAX_IN_FLIGHT)

    async def close(self) -> None:
        """Close the guard's HTTP client (after the browser context is closed)."""
        await self._client.aclose()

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
            async with self._in_flight:
                # A whole-response deadline: httpx's timeout is per read, so a server that
                # sends one byte at a time could otherwise hold a download slot for ever.
                status, headers, body = await asyncio.wait_for(
                    self._fetch(route), self.timeout_ms / 1000
                )
        except _Refused as refused:
            stats.skip(refused.reason)
            await route.abort("blockedbyclient")
            return
        except _RedirectBlocked as exc:
            await self._block(route, exc.target, exc.reason)
            return
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as exc:
            logger.debug("Request failed: %s (%s)", url, type(exc).__name__)
            await route.abort("failed")
            return
        await route.fulfill(status=status, headers=headers, body=body)

    async def _fetch(self, route: Route) -> tuple[int, dict[str, str], bytes]:
        """Download one request's response, streamed and capped. Redirects are not followed.

        Raises :class:`_Refused` for downloads and responses over a size limit (the transfer
        stops there), and :class:`_RedirectBlocked` for a redirect to an unsafe URL.
        """
        request = route.request
        sent = {
            name: value
            for name, value in (await request.all_headers()).items()
            if not name.startswith(":") and name.lower() not in _DROP_REQUEST_HEADERS
        }
        sent["accept-encoding"] = "gzip, deflate"  # what _CappedDecoder can decode
        stats, limits = self.stats, self.limits
        outgoing = self._client.build_request(
            request.method, request.url, headers=sent, content=request.post_data_buffer
        )
        response = await self._client.send(outgoing, stream=True)
        try:
            if 300 <= response.status_code < 400 and "location" in response.headers:
                target = urljoin(request.url, response.headers["location"])
                try:
                    await self.checker.check_async(target)
                except UnsafeUrlError as exc:
                    raise _RedirectBlocked(target, str(exc)) from exc
            disposition = response.headers.get("content-disposition", "")
            if disposition.lower().startswith("attachment"):
                raise _Refused("download")
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > limits.max_response_bytes:
                raise _Refused("too_large")
            decoder = _CappedDecoder(response.headers.get("content-encoding", ""))
            chunks: list[bytes] = []
            size = 0
            # Raw bytes, decoded here: httpx would inflate a whole network read at once, so a
            # small gzip body could expand to many MB before the size check (re-check N1).
            async for raw in response.aiter_raw():
                chunk = decoder.decode(raw, limits.max_response_bytes - size)
                size += len(chunk)
                stats.bytes += len(chunk)
                if size > limits.max_response_bytes:
                    raise _Refused("too_large")
                if stats.bytes > limits.max_total_bytes:
                    raise _Refused("byte_limit")
                chunks.append(chunk)
        finally:
            await response.aclose()
        return response.status_code, _response_headers(response.headers), b"".join(chunks)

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
