"""The scanner's browser: no downloads, popups, permissions or WebRTC; per-scan caps."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from accessagent.crawler.url_safety import UrlSafetyChecker
from accessagent.scanner import run_scan
from accessagent.session import ScanSession, open_session
from conftest import SiteServer, make_test_settings

pytestmark = pytest.mark.browser


def sandbox_settings():
    return make_test_settings().model_copy(
        update={
            "max_pages_per_scan": 1,
            "keyboard_enabled": False,
            "max_requests_per_scan": 40,
            "max_response_mb": 1.0,
        }
    )


@pytest.fixture
async def session() -> AsyncIterator[ScanSession]:
    settings = sandbox_settings()
    async with open_session(settings, UrlSafetyChecker(allow_localhost=True)) as scan_session:
        yield scan_session


async def test_scan_of_hostile_page_hits_every_limit(site_server: SiteServer) -> None:
    result = await run_scan(site_server.url("/sandbox.html"), sandbox_settings())
    assert result.pages[0].error is None  # the page itself was still audited
    notes = " ".join(result.notes)
    assert "downloads cancelled" in notes
    assert "responses over the size limit aborted" in notes
    assert "audio/video requests skipped" in notes
    assert "requests over the per-scan limit aborted" in notes
    assert "popup windows closed" in notes


async def test_popups_are_closed(session: ScanSession, site_server: SiteServer) -> None:
    page = await session.context.new_page()
    await page.goto(site_server.url("/sandbox.html"), wait_until="load")
    for _ in range(50):
        if session.guard.stats.skipped.get("popup"):
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.2)
    assert session.guard.stats.skipped.get("popup") == 1
    assert [p for p in session.context.pages if p is not page] == []


async def test_permission_prompts_are_denied(session: ScanSession, site_server: SiteServer) -> None:
    page = await session.context.new_page()
    await page.goto(site_server.url("/about.html"))
    outcome = await page.evaluate(
        """async () => {
          const timeout = (ms) => new Promise((r) => setTimeout(() => r('timeout'), ms));
          const geo = new Promise((resolve) => navigator.geolocation.getCurrentPosition(
            () => resolve('granted'), (e) => resolve('denied')));
          const media = navigator.mediaDevices
            ? navigator.mediaDevices.getUserMedia({ video: true })
                .then(() => 'granted', () => 'denied')
            : Promise.resolve('denied');
          const notify = Notification.requestPermission();
          return {
            geolocation: await Promise.race([geo, timeout(5000)]),
            camera: await Promise.race([media, timeout(5000)]),
            notifications: await Promise.race([notify, timeout(5000)]),
          };
        }"""
    )
    assert outcome["geolocation"] == "denied"
    assert outcome["camera"] == "denied"
    assert outcome["notifications"] in {"denied", "default"}


async def test_webrtc_is_not_available(session: ScanSession, site_server: SiteServer) -> None:
    """WebRTC bypasses request routing, so pages must not be able to use it at all."""
    page = await session.context.new_page()
    await page.goto(site_server.url("/about.html"))
    kinds = await page.evaluate(
        "() => [typeof RTCPeerConnection, typeof webkitRTCPeerConnection, typeof RTCDataChannel]"
    )
    assert kinds == ["undefined", "undefined", "undefined"]


TURN_PAGE_SCRIPT = """async (port) => {
  const sources = { main: () => window };
  sources.iframe = () => {
    const f = document.createElement('iframe');
    document.body.appendChild(f);
    return f.contentWindow;
  };
  sources.popup = () => window.open('about:blank');
  const used = [];
  for (const [name, get] of Object.entries(sources)) {
    let w;
    try { w = get(); } catch (e) { continue; }
    if (!w) continue;
    const Ctor = w.RTCPeerConnection || w.webkitRTCPeerConnection;
    if (typeof Ctor !== 'function') continue;
    try {
      const pc = new Ctor({ iceServers: [{
        urls: 'turn:127.0.0.1:' + port + '?transport=tcp', username: 'u', credential: 'p' }] });
      pc.createDataChannel('x');
      await pc.setLocalDescription(await pc.createOffer());
      used.push(name);
    } catch (e) { /* blocked */ }
  }
  await new Promise((r) => setTimeout(r, 3000));
  return used;
}"""


async def test_webrtc_turn_over_tcp_opens_no_connection(
    session: ScanSession, site_server: SiteServer
) -> None:
    """Regression (security review finding 2): TURN over TCP bypassed request routing."""
    connections: list[str] = []

    async def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connections.append("connected")
        writer.close()

    server = await asyncio.start_server(on_connect, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        page = await session.context.new_page()
        await page.goto(site_server.url("/about.html"))
        used = await page.evaluate(TURN_PAGE_SCRIPT, port)
        await asyncio.sleep(0.5)
    finally:
        server.close()
        await server.wait_closed()
    assert used == [], f"WebRTC was available via {used}"
    assert connections == []
