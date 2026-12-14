"""Runs scans in the background for the web API and keeps their live progress events.

Each scan runs in a worker thread with its own event loop: Playwright needs an event loop that
supports subprocesses, which is not guaranteed for the server's loop on every platform. Progress
events are handed back to the server loop with ``call_soon_threadsafe``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from accessagent.browser import BrowserLaunchError
from accessagent.config import Settings
from accessagent.crawler.url_safety import UnsafeUrlError, UrlSafetyChecker
from accessagent.crawler.urls import normalize_url
from accessagent.models import ScanResult
from accessagent.report.html import save_report
from accessagent.scanner import new_scan_id, run_scan, save_result

from .storage import ScanRecord, ScanStore

logger = logging.getLogger(__name__)

MAX_EVENTS_PER_SCAN = 2000
KEEP_FINISHED_SCANS = 20

# (url, settings, scan_id, scan_dir, on_event) -> result; replaced in tests.
ScanRunner = Callable[
    [str, Settings, str, Path, Callable[[dict], None], bool], Awaitable[ScanResult]
]


async def default_runner(
    url: str,
    settings: Settings,
    scan_id: str,
    scan_dir: Path,
    on_event: Callable[[dict], None],
    fix: bool,
) -> ScanResult:
    return await run_scan(
        url,
        settings,
        screenshot_dir=scan_dir,
        screenshot_base=scan_dir,
        fix=fix,
        on_event=on_event,
        scan_id=scan_id,
    )


class ScanRejectedError(Exception):
    """The request is not allowed (bad URL, unsafe target)."""


class RateLimitedError(Exception):
    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class ScanEvents:
    """Event log of one scan plus a condition for waiting listeners."""

    events: list[dict[str, Any]] = field(default_factory=list)
    finished: bool = False
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def add(self, event: dict[str, Any]) -> None:
        if len(self.events) < MAX_EVENTS_PER_SCAN or event.get("type") in {"done", "failed"}:
            self.events.append(event)
        self.changed.set()


class RateLimiter:
    """Sliding one-hour window per client key."""

    def __init__(self, per_hour: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.per_hour = per_hour
        self.clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = self.clock()
        hits = self._hits[key]
        while hits and now - hits[0] > 3600:
            hits.popleft()
        if len(hits) >= self.per_hour:
            raise RateLimitedError(
                f"Limit of {self.per_hour} scans per hour reached.",
                retry_after=int(3600 - (now - hits[0])) + 1,
            )
        hits.append(now)


class ScanManager:
    def __init__(
        self,
        settings: Settings,
        store: ScanStore,
        *,
        runner: ScanRunner = default_runner,
    ) -> None:
        self.settings = settings
        self.store = store
        self.runner = runner
        self.limiter = RateLimiter(settings.api_scans_per_hour_per_ip)
        self.events: dict[str, ScanEvents] = {}
        self._active: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._semaphore = asyncio.Semaphore(settings.api_max_concurrent_scans)

    def scan_dir(self, scan_id: str) -> Path:
        return self.settings.data_dir / scan_id

    async def start(
        self,
        url: str,
        *,
        client: str,
        max_pages: int | None,
        fix: bool,
        use_llm: bool,
    ) -> ScanRecord:
        """Validate the request, enforce limits, and start the scan in the background."""
        start_url = normalize_url(url.strip())
        if start_url is None:
            raise ScanRejectedError("Enter a full http:// or https:// address.")
        checker = UrlSafetyChecker(allow_localhost=self.settings.allow_localhost)
        try:
            await checker.check_async(start_url)
        except UnsafeUrlError as exc:
            raise ScanRejectedError(f"This address cannot be scanned: {exc}") from exc
        if len(self._active) >= self.settings.api_max_queued_scans:
            raise RateLimitedError("The server is busy. Try again in a few minutes.", 60)
        self.limiter.check(client)

        # Server-side limits: the client can only ask for less, never for more.
        pages = min(max_pages or self.settings.max_pages_per_scan, self.settings.max_pages_per_scan)
        llm = use_llm and self.settings.api_allow_llm and self.settings.llm_enabled
        options = {"max_pages": pages, "fix": fix, "llm": llm}
        scan_id = new_scan_id()
        record = self.store.create(scan_id, start_url, options)
        self.events[scan_id] = ScanEvents()
        self._active.add(scan_id)
        task = asyncio.create_task(self._run(scan_id, start_url, options))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return record

    async def _run(self, scan_id: str, url: str, options: dict[str, Any]) -> None:
        loop = asyncio.get_running_loop()
        log = self.events[scan_id]

        def on_event(event: dict[str, Any]) -> None:  # called from the worker thread
            loop.call_soon_threadsafe(log.add, event)

        settings = self.settings.model_copy(
            update={"max_pages_per_scan": options["max_pages"], "llm_enabled": options["llm"]}
        )
        scan_dir = self.scan_dir(scan_id)
        try:
            async with self._semaphore:
                self.store.update(scan_id, status="running")
                log.add({"type": "status", "status": "running"})
                result = await asyncio.to_thread(
                    _run_in_thread, self.runner, url, settings, scan_id, scan_dir, on_event,
                    options["fix"], self._hard_timeout(),
                )  # fmt: skip
            await asyncio.to_thread(self._save, result, scan_dir)
            fix_counts = result.fix_counts()
            self.store.update(
                scan_id,
                status="done",
                finished_at=datetime.now(UTC),
                score=result.score,
                issue_count=len(result.issues),
                pages_scanned=sum(1 for p in result.pages if p.error is None),
                fixes_verified=fix_counts["verified"],
                fixes_total=len(result.fixes),
            )
            log.add({"type": "done", "score": result.score, "issues": len(result.issues)})
        except Exception as exc:  # report every failure to the user, never crash the server
            message = _public_error(exc)
            logger.warning("Scan %s failed: %s", scan_id, message)
            self.store.update(
                scan_id, status="failed", finished_at=datetime.now(UTC), error=message
            )
            log.add({"type": "failed", "error": message})
        finally:
            log.finished = True
            log.changed.set()
            self._active.discard(scan_id)
            self._forget_old_events()

    def _hard_timeout(self) -> float:
        # crawl + audit are limited by scan_timeout_seconds; fix + verify get the same again.
        return self.settings.scan_timeout_seconds * 2 + 60

    @staticmethod
    def _save(result: ScanResult, scan_dir: Path) -> None:
        save_result(result, scan_dir / "result.json")
        save_report(result, scan_dir / "report.html", evidence_base=scan_dir)

    def _forget_old_events(self) -> None:
        finished = [sid for sid, log in self.events.items() if log.finished]
        for scan_id in finished[:-KEEP_FINISHED_SCANS]:
            del self.events[scan_id]

    def load_result(self, scan_id: str) -> ScanResult | None:
        path = self.scan_dir(scan_id) / "result.json"
        try:
            return ScanResult.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    async def shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()


def _run_in_thread(
    runner: ScanRunner,
    url: str,
    settings: Settings,
    scan_id: str,
    scan_dir: Path,
    on_event: Callable[[dict], None],
    fix: bool,
    timeout: float,
) -> ScanResult:
    scan_dir.mkdir(parents=True, exist_ok=True)
    return asyncio.run(
        asyncio.wait_for(runner(url, settings, scan_id, scan_dir, on_event, fix), timeout)
    )


def _public_error(exc: BaseException) -> str:
    """A message that is safe to show to users (no paths, no secrets, no tracebacks)."""
    if isinstance(exc, TimeoutError):
        return "The scan took too long and was stopped."
    if isinstance(exc, UnsafeUrlError):
        return f"This address cannot be scanned: {exc}"
    if isinstance(exc, BrowserLaunchError):
        return "The browser could not be started on the server."
    return f"The scan failed ({type(exc).__name__})."
