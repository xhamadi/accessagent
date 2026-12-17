"""The response size cap stops the download itself (security review finding 4).

A server streams a large body, with and without a ``Content-Length``. The guard must stop
reading at the cap, so the server can send only a little more than the cap (socket buffers),
not the whole body.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import threading
import tracemalloc
import zlib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from playwright.async_api import async_playwright

from accessagent.browser import (
    MB,
    GuardLimits,
    RequestGuard,
    _CappedDecoder,
    _Refused,
    launch_browser,
    new_context,
)
from accessagent.config import Settings
from accessagent.crawler.url_safety import UrlSafetyChecker

pytestmark = pytest.mark.browser

BODY_MB = 40
CHUNK = 64 * 1024
GZIP_MB = 100
GZIP_BODY = gzip.compress(b"\0" * (GZIP_MB * MB), compresslevel=9)  # ~100 KB on the wire
GZIP_PAGE = b"""<!DOCTYPE html><html lang="en"><head><title>Gz</title></head><body><script>
for (let i = 0; i < 8; i++) fetch('/gz.bin?' + i).catch(() => {});
</script></body></html>"""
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
        if self.path == "/gz":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(GZIP_PAGE)
            return
        if self.path.startswith("/gz.bin"):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(GZIP_BODY)))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(GZIP_BODY)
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


async def test_compressed_responses_are_capped_while_decoding(
    big_server: _Server, test_settings: Settings
) -> None:
    """Regression (re-check N1): gzip bodies were inflated in memory before the size check."""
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
            tracemalloc.start()
            try:
                await page.goto(base + "/gz", wait_until="load")
                for _ in range(100):
                    if guard.stats.skipped.get("too_large", 0) >= 8:
                        break
                    await asyncio.sleep(0.1)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        finally:
            await guard.close()
            await browser.close()
    assert guard.stats.skipped.get("too_large") == 8
    # Eight 100 MB bombs, 1 MB cap each: memory must stay near the caps, not the bombs.
    assert peak < 40 * MB, peak // MB


def _raw_deflate(data: bytes) -> bytes:
    """Deflate without the zlib header, as some servers send it."""
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(data) + compressor.flush()


@pytest.mark.parametrize(
    ("encoding", "encode"),
    [
        ("gzip", gzip.compress),
        ("deflate", zlib.compress),
        ("deflate", lambda d: _raw_deflate(d)),
        ("", lambda d: d),
    ],
)
def test_capped_decoder_formats(encoding: str, encode) -> None:
    data = b"hello world " * 100
    body = encode(data)
    decoder = _CappedDecoder(encoding)
    out = b"".join(decoder.decode(body[i : i + 7], 10_000) for i in range(0, len(body), 7))
    assert out == data


def test_capped_decoder_stops_at_the_cap_and_refuses_unknown_encodings() -> None:
    decoder = _CappedDecoder("gzip")
    assert len(decoder.decode(gzip.compress(b"\0" * MB), 1000)) == 1001
    with pytest.raises(_Refused):
        _CappedDecoder("br")
