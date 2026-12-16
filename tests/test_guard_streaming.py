"""The response size cap stops the download itself (security review finding 4).

A server streams a large body, with and without a ``Content-Length``. The guard must stop
reading at the cap, so the server can send only a little more than the cap (socket buffers),
not the whole body.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from playwright.async_api import async_playwright

from accessagent.browser import MB, GuardLimits, RequestGuard, launch_browser, new_context
from accessagent.config import Settings
from accessagent.crawler.url_safety import UrlSafetyChecker

pytestmark = pytest.mark.browser

BODY_MB = 40
CHUNK = 64 * 1024
PAGE = b"""<!DOCTYPE html><html lang="en"><head><title>Big</title></head><body>
<img src="/declared.bin" alt=""><img src="/undeclared.bin" alt=""></body></html>"""


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    sent: dict[str, int]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # close-delimited bodies: no Content-Length needed
    server: _Server

    def do_GET(self) -> None:
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Set-Cookie", "a=1; Path=/")
            self.send_header("Set-Cookie", "b=2; Path=/")
            self.end_headers()
            self.wfile.write(PAGE)
            return
        if self.path == "/cookies":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write((self.headers.get("Cookie") or "").encode())
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        if self.path == "/declared.bin":
            self.send_header("Content-Length", str(BODY_MB * MB))
        self.end_headers()
        self.server.sent[self.path] = 0
        chunk = b"0" * CHUNK
        try:
            for _ in range(BODY_MB * MB // CHUNK):
                self.wfile.write(chunk)
                self.server.sent[self.path] += CHUNK
        except OSError:
            pass  # the guard hung up: that is the point

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def big_server() -> Iterator[_Server]:
    server = _Server(("127.0.0.1", 0), _Handler)
    server.sent = {}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


async def test_size_cap_stops_the_download(big_server: _Server, test_settings: Settings) -> None:
    base = f"http://127.0.0.1:{big_server.server_address[1]}"
    guard = RequestGuard(
        UrlSafetyChecker(allow_localhost=True),
        timeout_ms=20_000,
        limits=GuardLimits(max_response_bytes=1 * MB),
    )
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, test_settings)
        try:
            context = await new_context(browser, test_settings)
            await guard.install(context)
            page = await context.new_page()
            await page.goto(base + "/", wait_until="load")
            # The page's own cookies still work through the guard (two Set-Cookie headers).
            await page.goto(base + "/cookies")
            cookies = await page.inner_text("body")
        finally:
            await guard.close()
            await browser.close()
    assert guard.stats.skipped.get("too_large") == 2
    assert sorted(cookies.replace(" ", "").split(";")) == ["a=1", "b=2"]
    # Declared too large: refused before the body is read.
    assert big_server.sent.get("/declared.bin", 0) < 8 * MB
    # No length given: reading stops at the cap.
    assert big_server.sent.get("/undeclared.bin", 0) < 8 * MB
    assert guard.stats.bytes < 4 * MB
