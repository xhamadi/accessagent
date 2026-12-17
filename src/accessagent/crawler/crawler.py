"""Same-site crawler: breadth-first over links, with sitemap URLs as a fallback queue.

The crawler yields each successfully loaded page while it is still open, so auditors can run
on the live DOM without loading the page twice. It enforces the page and time limits,
robots.txt, the URL safety policy and a delay between page loads.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal

import httpx
from playwright.async_api import BrowserContext, Error
from playwright.async_api import Page as PlaywrightPage
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from accessagent.config import Settings
from accessagent.crawler.robots import RobotsPolicy, load_robots
from accessagent.crawler.sitemap import default_sitemap_url, discover_sitemap_urls
from accessagent.crawler.url_safety import UnsafeUrlError, UrlSafetyChecker
from accessagent.crawler.urls import has_non_html_extension, is_same_site, normalize_url
from accessagent.isolated_world import page_eval
from accessagent.models import Page, SkippedUrl, StopReason

logger = logging.getLogger(__name__)

NETWORK_IDLE_WAIT_MS = 3_000
MAX_RECORDED_SKIPS = 200
# Run in our isolated world (the page cannot tamper with it), with the script timeout.
LINK_SCRIPT = """() => ({
  title: document.title,
  links: Array.from(document.querySelectorAll('a[href], area[href]'), (e) => e.href)
    .filter((href) => typeof href === 'string' && href),
})"""

MAX_LINKS_PER_PAGE = 5000

FoundVia = Literal["start", "link", "sitemap"]


@dataclass(frozen=True)
class _Target:
    url: str
    depth: int
    found_via: FoundVia


@dataclass
class VisitedPage:
    """A loaded page, open in the browser, together with its record."""

    page: PlaywrightPage
    record: Page


class Crawler:
    """Discovers and loads the pages of one site. Use :meth:`crawl` as an async iterator."""

    def __init__(
        self,
        context: BrowserContext,
        client: httpx.AsyncClient,
        checker: UrlSafetyChecker,
        settings: Settings,
        *,
        max_pages: int,
        deadline: float,
    ) -> None:
        self._context = context
        self._client = client
        self._checker = checker
        self._settings = settings
        self._max_pages = max_pages
        self._deadline = deadline

        self.pages: list[Page] = []
        self.skipped: list[SkippedUrl] = []
        self.stop_reason: StopReason = "completed"
        self.robots: RobotsPolicy | None = None

        self._link_queue: deque[_Target] = deque()
        self._sitemap_queue: deque[_Target] = deque()
        self._seen: set[str] = set()
        self._last_load: float | None = None
        self._delay = settings.crawl_delay_seconds

    async def crawl(self, start_url: str) -> AsyncIterator[VisitedPage]:
        """Yield loaded pages, starting at ``start_url``. The page is closed after each step."""
        start = normalize_url(start_url)
        if start is None:
            raise UnsafeUrlError(f"not a crawlable http(s) URL: {start_url!r}")
        self._start = start

        self.robots = await load_robots(self._client, start, self._checker)
        robots_delay = self.robots.crawl_delay()
        if robots_delay:
            capped = min(robots_delay, self._settings.max_robots_crawl_delay_seconds)
            self._delay = max(self._delay, capped)

        self._enqueue(start, depth=0, found_via="start")
        await self._load_sitemaps(start)

        while True:
            if len(self.pages) >= self._max_pages:
                self.stop_reason = "max_pages"
                break
            if time.monotonic() >= self._deadline:
                self.stop_reason = "time_limit"
                break
            target = self._next_target()
            if target is None:
                break
            if not self._is_crawlable(target):
                continue
            visited = await self._load(target)
            if visited is None:
                continue
            try:
                yield visited
            finally:
                await visited.page.close()

        self._record_leftovers()

    @property
    def _policy(self) -> RobotsPolicy:
        if self.robots is None:
            raise RuntimeError("robots.txt has not been loaded yet")
        return self.robots

    # --- queue -------------------------------------------------------------------------

    def _enqueue(self, url: str, *, depth: int, found_via: FoundVia) -> None:
        normalized = normalize_url(url)
        if normalized is None or normalized in self._seen:
            return
        if not is_same_site(normalized, self._start):
            return
        self._seen.add(normalized)
        target = _Target(normalized, depth, found_via)
        (self._sitemap_queue if found_via == "sitemap" else self._link_queue).append(target)

    def _next_target(self) -> _Target | None:
        if self._link_queue:
            return self._link_queue.popleft()
        if self._sitemap_queue:
            return self._sitemap_queue.popleft()
        return None

    async def _load_sitemaps(self, start: str) -> None:
        sitemap_urls = [u for u in self._policy.sitemaps() if is_same_site(u, start)]
        if not sitemap_urls:
            sitemap_urls = [default_sitemap_url(start)]
        urls = await discover_sitemap_urls(
            self._client, sitemap_urls, self._checker, limit=self._max_pages * 5
        )
        for url in urls:
            self._enqueue(url, depth=1, found_via="sitemap")
        logger.debug("Sitemaps gave %d same-site URLs", len(urls))

    # --- checks ------------------------------------------------------------------------

    def _skip(self, url: str, reason: str, detail: str | None = None) -> None:
        if len(self.skipped) < MAX_RECORDED_SKIPS:
            self.skipped.append(SkippedUrl(url=url, reason=reason, detail=detail))  # type: ignore[arg-type]

    def _is_crawlable(self, target: _Target) -> bool:
        if has_non_html_extension(target.url):
            self._skip(target.url, "not_html", "file extension")
            return False
        if not self._policy.can_fetch(target.url):
            self._skip(target.url, "robots_txt")
            return False
        try:
            self._checker.check(target.url)
        except UnsafeUrlError as exc:
            logger.info("Skipping unsafe URL %s: %s", target.url, exc)
            self._skip(target.url, "unsafe_url", exc.public)
            return False
        return True

    def _record_leftovers(self) -> None:
        if self.stop_reason == "completed":
            return
        for target in [*self._link_queue, *self._sitemap_queue]:
            self._skip(target.url, self.stop_reason)

    # --- loading -----------------------------------------------------------------------

    async def _wait_for_rate_limit(self) -> None:
        if self._last_load is None or self._delay <= 0:
            return
        wait = self._last_load + self._delay - time.monotonic()
        wait = min(wait, self._deadline - time.monotonic())
        if wait > 0:
            await asyncio.sleep(wait)

    async def _load(self, target: _Target) -> VisitedPage | None:
        await self._wait_for_rate_limit()
        self._last_load = time.monotonic()
        timeout_ms = self._settings.page_timeout_seconds * 1000
        record = Page(url=target.url, depth=target.depth, found_via=target.found_via)
        page = await self._context.new_page()
        page.set_default_timeout(timeout_ms)
        started = time.perf_counter()
        try:
            response = await page.goto(target.url, wait_until="load", timeout=timeout_ms)
            # Busy pages (analytics, polling) never go idle; "load" is enough then.
            with contextlib.suppress(PlaywrightTimeoutError):
                await page.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_WAIT_MS)
        except Error as exc:
            record.error = _describe_load_error(exc.message)
            self.pages.append(record)
            await page.close()
            logger.warning("Failed to load %s: %s", target.url, record.error)
            return None

        record.load_time_ms = round((time.perf_counter() - started) * 1000)
        record.status_code = response.status if response else None
        final_url = normalize_url(page.url) or page.url
        record.final_url = final_url

        skip_reason = self._post_load_skip_reason(target, final_url, response)
        if skip_reason is not None:
            await page.close()
            if skip_reason == "not_html":
                self._skip(target.url, "not_html", "content type")
            elif skip_reason == "redirected off-site":
                self._skip(target.url, "off_site", f"redirected to {final_url}")
            else:
                logger.info("Skipping %s: %s", target.url, skip_reason)
            return None

        self._seen.add(final_url)
        try:
            found = await page_eval(page, LINK_SCRIPT)
        except Error as exc:  # includes a page that stopped responding
            logger.warning("Could not read links on %s: %s", final_url, exc.message[:120])
            found = {"title": None, "links": []}
        record.title = (found.get("title") or None) if isinstance(found, dict) else None
        self.pages.append(record)
        if record.status_code is not None and record.status_code >= 400:
            record.error = f"HTTP {record.status_code}"
            await page.close()
            return None

        links = found.get("links") if isinstance(found, dict) else None
        for href in (links or [])[:MAX_LINKS_PER_PAGE]:
            if isinstance(href, str):
                self._enqueue(href, depth=target.depth + 1, found_via="link")
        return VisitedPage(page=page, record=record)

    def _post_load_skip_reason(
        self, target: _Target, final_url: str, response: object
    ) -> str | None:
        if not is_same_site(final_url, self._start):
            return "redirected off-site"
        if final_url != target.url and final_url in self._seen and self._already_visited(final_url):
            return "duplicate after redirect"
        headers = getattr(response, "headers", None) or {}
        content_type = headers.get("content-type", "text/html")
        if "html" not in content_type.lower():
            return "not_html"
        return None

    def _already_visited(self, url: str) -> bool:
        return any(p.final_url == url or p.url == url for p in self.pages)


def _describe_load_error(message: str) -> str:
    """Turn a Playwright navigation error into a short, readable reason."""
    first_line = message.splitlines()[0] if message else "unknown error"
    if "ERR_BLOCKED_BY_CLIENT" in first_line:
        return "blocked: the page redirected to an unsafe (internal) address"
    if "Timeout" in first_line:
        return "timed out while loading"
    return first_line.removeprefix("Page.goto: ")
