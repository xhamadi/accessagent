"""Disk use stays bounded (security review finding 9): retention, cache pruning, screenshots."""

from __future__ import annotations

import os
import sqlite3
import struct
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from accessagent.agents.imaging import (
    MAX_FULL_PAGE_PX,
    MAX_SCREENSHOT_PIXELS,
    Box,
    ImageShrinker,
    crop_regions,
    full_page_screenshot,
)
from accessagent.api.app import create_app
from accessagent.browser import launch_browser, new_context
from accessagent.config import Settings
from accessagent.llm.cache import ResponseCache
from conftest import SiteServer
from test_api import make_settings


def _age_scan(db_path: Path, scan_id: str, days: int, status: str) -> None:
    created = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    with sqlite3.connect(db_path) as db:
        db.execute(
            "UPDATE scans SET created_at = ?, status = ? WHERE id = ?", (created, status, scan_id)
        )


def test_old_finished_scans_are_deleted(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, api_keep_scans_days=30)
    with TestClient(create_app(settings)) as client:
        manager = client.app.state.manager
        ids = ["20260101-000000-aaaaaa", "20260102-000000-bbbbbb", "20260103-000000-cccccc"]
        for scan_id in ids:
            manager.store.create(scan_id, "https://example.com/", {})
            folder = manager.scan_dir(scan_id)
            folder.mkdir(parents=True)
            (folder / "report.html").write_text("x", encoding="utf-8")
        _age_scan(settings.database_path, ids[0], 40, "done")  # old: deleted
        _age_scan(settings.database_path, ids[1], 40, "running")  # old but running: kept
        _age_scan(settings.database_path, ids[2], 5, "done")  # recent: kept
        manager.store.add_llm_calls("2000-01-01", "x", 5)
        assert manager.prune_old_scans() == 1
        assert manager.store.get(ids[0]) is None
        assert not manager.scan_dir(ids[0]).exists()
        assert manager.scan_dir(ids[1]).exists() and manager.scan_dir(ids[2]).exists()
        assert manager.store.llm_calls("2000-01-01") == 0


def test_retention_can_be_turned_off(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, api_keep_scans_days=0)
    with TestClient(create_app(settings)) as client:
        manager = client.app.state.manager
        manager.store.create("20260101-000000-aaaaaa", "https://example.com/", {})
        _age_scan(settings.database_path, "20260101-000000-aaaaaa", 4000, "done")
        assert manager.prune_old_scans() == 0
        assert manager.store.get("20260101-000000-aaaaaa") is not None


def test_expired_llm_cache_entries_are_deleted(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path, ttl_seconds=3600)
    cache.put("aa" + "0" * 62, "old")
    cache.put("bb" + "0" * 62, "new")
    old = tmp_path / "aa" / ("aa" + "0" * 62 + ".json")
    past = time.time() - 7200
    os.utime(old, (past, past))
    ResponseCache(tmp_path, ttl_seconds=3600)  # pruning happens when a scan opens the cache
    assert not old.exists()
    assert cache.get("bb" + "0" * 62) == "new"


@pytest.mark.browser
async def test_full_page_screenshot_height_is_capped(
    site_server: SiteServer, test_settings: Settings, tmp_path: Path
) -> None:
    path = tmp_path / "shot.png"
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, test_settings)
        try:
            context = await new_context(browser, test_settings)
            page = await context.new_page()
            await page.goto(site_server.url("/tall.html"))
            await full_page_screenshot(page, path)
        finally:
            await browser.close()
    _width, height = struct.unpack(">II", path.read_bytes()[16:24])  # PNG IHDR
    assert height <= MAX_FULL_PAGE_PX
    assert height >= MAX_FULL_PAGE_PX - 50


@pytest.mark.browser
async def test_wide_page_screenshots_stay_within_the_pixel_budget(
    site_server: SiteServer, test_settings: Settings, tmp_path: Path
) -> None:
    """Regression (re-check N3): crop_regions took a full-width 180 Mpx screenshot."""
    sizes: list[tuple[int, int]] = []
    path = tmp_path / "shot.png"
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, test_settings)
        try:
            context = await new_context(browser, test_settings)
            page = await context.new_page()
            await page.goto(site_server.url("/wide.html"))
            original = page.screenshot

            async def recording_screenshot(**kwargs):
                png = await original(**kwargs)
                sizes.append(struct.unpack(">II", png[16:24]))
                return png

            page.screenshot = recording_screenshot  # type: ignore[method-assign]
            crops = await crop_regions(
                page,
                [(Box(8, 60, 50, 50), (10.0, 10.0))],
                ImageShrinker(context),
                max_px=200,
                quality=0.7,
            )
            await full_page_screenshot(page, path)
        finally:
            await browser.close()
    assert crops[0] is not None
    assert sizes, "no screenshot was taken"
    for width, height in sizes:
        assert width * height <= MAX_SCREENSHOT_PIXELS, (width, height)
    width, height = struct.unpack(">II", path.read_bytes()[16:24])
    assert width * height <= MAX_SCREENSHOT_PIXELS
    assert width <= MAX_FULL_PAGE_PX
