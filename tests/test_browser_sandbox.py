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


async def test_webrtc_cannot_reach_the_network(
    session: ScanSession, site_server: SiteServer
) -> None:
    page = await session.context.new_page()
    await page.goto(site_server.url("/about.html"))
    candidates = await page.evaluate(
        """async () => {
          const pc = new RTCPeerConnection({ iceServers: [{ urls: 'stun:10.255.255.9:3478' }] });
          const found = [];
          pc.onicecandidate = (e) => { if (e.candidate && e.candidate.candidate) {
            found.push(e.candidate.candidate); } };
          pc.createDataChannel('probe');
          await pc.setLocalDescription(await pc.createOffer());
          await new Promise((r) => setTimeout(r, 3000));
          pc.close();
          return found;
        }"""
    )
    udp = [c for c in candidates if " udp " in c.lower()]
    assert udp == [], candidates
