"""Runs a complete Phase 1 scan: crawl the site, audit each page with axe-core, take screenshots."""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from contextlib import aclosing
from datetime import UTC, datetime
from pathlib import Path

import httpx
from playwright.async_api import Error, async_playwright

from accessagent.agents.rule_auditor import audit_page, axe_version
from accessagent.browser import RequestGuard, launch_browser, new_context
from accessagent.config import Settings
from accessagent.crawler.crawler import Crawler, VisitedPage
from accessagent.crawler.url_safety import UnsafeUrlError, UrlSafetyChecker
from accessagent.crawler.urls import normalize_url
from accessagent.models import Issue, ScanResult

logger = logging.getLogger(__name__)


def new_scan_id() -> str:
    return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def _slug(url: str, max_len: int = 60) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", url.split("://", 1)[-1]).strip("-").lower()
    return slug[:max_len] or "page"


async def run_scan(
    url: str,
    settings: Settings,
    *,
    max_pages: int | None = None,
    screenshot_dir: Path | None = None,
    screenshot_base: Path | None = None,
) -> ScanResult:
    """Scan ``url`` and return the result.

    Screenshots are written to ``screenshot_dir/<scan_id>/`` (if given and enabled). Their paths
    in the result are relative to ``screenshot_base`` when given, so the JSON stays portable.

    Raises :class:`UnsafeUrlError` if the start URL is not allowed.
    """
    start_url = normalize_url(url)
    if start_url is None:
        raise UnsafeUrlError(f"not a valid http(s) URL: {url!r}")
    checker = UrlSafetyChecker(allow_localhost=settings.allow_localhost)
    await checker.check_async(start_url)

    max_pages = min(max_pages or settings.max_pages_per_scan, settings.max_pages_per_scan)
    scan_id = new_scan_id()
    started_at = datetime.now(UTC)
    deadline = time.monotonic() + settings.scan_timeout_seconds
    issues: list[Issue] = []
    shot_dir = screenshot_dir / scan_id if screenshot_dir and settings.save_screenshots else None
    if shot_dir is not None:
        shot_dir.mkdir(parents=True, exist_ok=True)

    async with (
        async_playwright() as playwright,
        httpx.AsyncClient(
            timeout=settings.page_timeout_seconds,
            headers={"User-Agent": settings.user_agent},
            trust_env=False,
        ) as client,
    ):
        browser = await launch_browser(playwright, settings)
        browser_name = f"{settings.browser_channel or 'chromium'} {browser.version}"
        try:
            context = await new_context(browser, settings)
            guard = RequestGuard(checker, timeout_ms=settings.page_timeout_seconds * 1000)
            await guard.install(context)
            crawler = Crawler(
                context, client, checker, settings, max_pages=max_pages, deadline=deadline
            )
            async with aclosing(crawler.crawl(start_url)) as visits:
                async for visit in visits:
                    issues.extend(
                        await _process_page(
                            visit,
                            settings,
                            shot_dir,
                            screenshot_base,
                            index=len(crawler.pages),
                        )
                    )
        finally:
            await browser.close()

    return ScanResult(
        scan_id=scan_id,
        target_url=start_url,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        stop_reason=crawler.stop_reason,
        max_pages=max_pages,
        browser=browser_name,
        axe_version=axe_version(),
        pages=crawler.pages,
        issues=issues,
        skipped=crawler.skipped,
        blocked_requests=guard.blocked,
    )


async def _process_page(
    visit: VisitedPage,
    settings: Settings,
    screenshot_dir: Path | None,
    screenshot_base: Path | None,
    *,
    index: int,
) -> list[Issue]:
    """Audit one open page and save its screenshot. Errors are recorded, never raised."""
    record = visit.record
    page_url = record.final_url or record.url
    step_timeout = settings.page_timeout_seconds * 2
    issues: list[Issue] = []
    try:
        result = await asyncio.wait_for(audit_page(visit.page, page_url), step_timeout)
        issues = result.issues
        record.issue_count = len(issues)
        record.needs_review_count = result.needs_review
    except (Error, TimeoutError) as exc:
        record.error = f"axe audit failed: {_short(exc)}"
        logger.warning("axe audit failed on %s: %s", page_url, _short(exc))

    if screenshot_dir is not None:
        path = screenshot_dir / f"{index:03d}-{_slug(page_url)}.png"
        try:
            await asyncio.wait_for(visit.page.screenshot(path=path, full_page=True), step_timeout)
            shown = path.relative_to(screenshot_base) if screenshot_base else path
            record.screenshot_path = shown.as_posix()
        except (Error, TimeoutError, ValueError) as exc:
            logger.warning("Screenshot failed on %s: %s", page_url, _short(exc))
    logger.info("Scanned %s: %d issues", page_url, len(issues))
    return issues


def _short(exc: BaseException) -> str:
    text = getattr(exc, "message", None) or str(exc) or type(exc).__name__
    return text.splitlines()[0]


def save_result(result: ScanResult, path: Path) -> None:
    """Write the scan result as pretty-printed JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
