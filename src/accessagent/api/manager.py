"""Runs scans in the background for the web API and keeps their live progress events.

Each scan runs in a worker thread with its own event loop: Playwright needs an event loop that
supports subprocesses, which is not guaranteed for the server's loop on every platform. Progress
events are handed back to the server loop with ``call_soon_threadsafe``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
import sqlite3
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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

SCAN_ID_PATTERN = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")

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
    """Sliding one-hour window per client key. Idle clients are forgotten."""

    WINDOW = 3600.0
    PURGE_EVERY = 60.0

    def __init__(self, per_hour: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.per_hour = per_hour
        self.clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._last_purge = clock()

    def _purge(self, now: float) -> None:
        if now - self._last_purge < self.PURGE_EVERY:
            return
        self._last_purge = now
        stale = [k for k, hits in self._hits.items() if not hits or now - hits[-1] > self.WINDOW]
        for key in stale:
            del self._hits[key]

    def check(self, key: str) -> None:
        now = self.clock()
        self._purge(now)
        hits = self._hits[key]
        while hits and now - hits[0] > 3600:
            hits.popleft()
        if len(hits) >= self.per_hour:
            raise RateLimitedError(
                f"Limit of {self.per_hour} scans per hour reached.",
                retry_after=int(3600 - (now - hits[0])) + 1,
            )
        hits.append(now)


class WorkerTimeBudget:
    """Scan worker seconds per client key in a sliding one-hour window."""

    WINDOW = 3600.0

    def __init__(self, seconds_per_hour: float, clock: Callable[[], float] = time.monotonic):
        self.seconds_per_hour = seconds_per_hour
        self.clock = clock
        self._used: dict[str, deque[tuple[float, float]]] = defaultdict(deque)

    def _purge(self, now: float) -> None:
        """Forget clients with nothing left in the window (else every key ever seen stays)."""
        stale = [k for k, entries in self._used.items() if now - entries[-1][0] > self.WINDOW]
        for key in stale:
            del self._used[key]

    def used(self, key: str) -> float:
        now = self.clock()
        entries = self._used.get(key)
        if entries is None:
            return 0.0
        while entries and now - entries[0][0] > self.WINDOW:
            entries.popleft()
        if not entries:
            del self._used[key]
            return 0.0
        return sum(seconds for _, seconds in entries)

    def check(self, key: str) -> None:
        if self.used(key) >= self.seconds_per_hour:
            oldest = self._used[key][0][0]
            raise RateLimitedError(
                "Your scans have used this hour's scan time. Try again later.",
                retry_after=int(self.WINDOW - (self.clock() - oldest)) + 1,
            )

    def add(self, key: str, seconds: float) -> None:
        now = self.clock()
        self._purge(now)
        self._used[key].append((now, seconds))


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
        self.worker_time = WorkerTimeBudget(settings.api_scan_seconds_per_hour_per_ip)
        self.events: dict[str, ScanEvents] = {}
        self._active: dict[str, str] = {}  # scan id -> client key
        # LLM calls promised to scans that are still running: (client, calls) per scan id.
        self._reserved: dict[str, tuple[str, int]] = {}
        self._tasks: set[asyncio.Task] = set()
        self._semaphore = asyncio.Semaphore(settings.api_max_concurrent_scans)

    def prune_old_scans(self) -> int:
        """Delete finished scans older than ``API_KEEP_SCANS_DAYS`` (records and folders)."""
        days = self.settings.api_keep_scans_days
        if days <= 0:
            return 0
        cutoff = datetime.now(UTC) - timedelta(days=days)
        removed = self.store.delete_finished_before(cutoff)
        root = self.settings.data_dir.resolve()
        for scan_id in removed:
            folder = self.scan_dir(scan_id).resolve()
            if SCAN_ID_PATTERN.fullmatch(scan_id) and folder.parent == root:
                shutil.rmtree(folder, ignore_errors=True)
        if removed:
            logger.info("Deleted %d scans older than %d days", len(removed), days)
        return len(removed)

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
            logger.info("Refused scan of %s: %s", start_url, exc)
            # Refused requests count against the hourly limit too, so the check cannot be
            # used as a free, unlimited probe.
            self.limiter.check(client)
            raise ScanRejectedError(f"This address cannot be scanned: {exc.public}.") from exc
        if len(self._active) >= self.settings.api_max_queued_scans:
            raise RateLimitedError("The server is busy. Try again in a few minutes.", 60)
        mine = sum(1 for owner in self._active.values() if owner == client)
        if mine >= self.settings.api_max_queued_per_ip:
            raise RateLimitedError(
                "You already have scans waiting or running. Try again when they finish.", 30
            )
        self.worker_time.check(client)
        self.limiter.check(client)

        # Server-side limits: the client can only ask for less, never for more.
        pages = min(max_pages or self.settings.max_pages_per_scan, self.settings.max_pages_per_scan)
        options: dict[str, Any] = {"max_pages": pages, "fix": fix, "llm": False, "llm_calls": 0}
        if use_llm and self.settings.api_allow_llm and self.settings.llm_enabled:
            calls, note = self._llm_allowance(client)
            options |= {"llm": calls > 0, "llm_calls": calls}
            if note:
                options["llm_note"] = note
        scan_id = new_scan_id()
        record = self.store.create(scan_id, start_url, options)
        self.events[scan_id] = ScanEvents()
        self._active[scan_id] = client
        if options["llm_calls"]:
            self._reserved[scan_id] = (client_hash(client), options["llm_calls"])
        task = asyncio.create_task(self._run(scan_id, start_url, options))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return record

    def _llm_allowance(self, client: str) -> tuple[int, str | None]:
        """LLM calls this scan may use, within the daily budgets (server-wide and per IP)."""
        today = _today()
        key = client_hash(client)
        reserved_all = sum(calls for _, calls in self._reserved.values())
        reserved_mine = sum(calls for owner, calls in self._reserved.values() if owner == key)
        left_all = self.settings.api_llm_calls_per_day - self.store.llm_calls(today) - reserved_all
        left_mine = (
            self.settings.api_llm_calls_per_day_per_ip
            - self.store.llm_calls(today, key)
            - reserved_mine
        )
        calls = max(0, min(self.settings.llm_max_calls_per_scan, left_all, left_mine))
        if calls > 0:
            return calls, None
        who = "your" if left_mine <= 0 < left_all else "this server's"
        return (
            0,
            f"The vision AI's daily budget ({who} share) is used up; this scan runs without it.",
        )

    def llm_calls_left_today(self) -> int:
        """LLM calls the web app may still use today (all users together)."""
        reserved = sum(calls for _, calls in self._reserved.values())
        used = self.store.llm_calls(_today())
        return max(0, self.settings.api_llm_calls_per_day - used - reserved)

    def _settle_llm(self, scan_id: str, result: ScanResult | None) -> None:
        """Replace the reservation by the calls the scan really made."""
        reservation = self._reserved.pop(scan_id, None)
        if reservation is None:
            return
        key, reserved = reservation
        # A failed scan's usage is unknown: count the whole reservation to stay on the safe side.
        used = reserved if result is None else (result.llm.calls if result.llm else 0)
        self.store.add_llm_calls(_today(), key, min(used, reserved))

    async def _run(self, scan_id: str, url: str, options: dict[str, Any]) -> None:
        loop = asyncio.get_running_loop()
        log = self.events[scan_id]

        def on_event(event: dict[str, Any]) -> None:  # called from the worker thread
            loop.call_soon_threadsafe(log.add, event)

        settings = self.settings.model_copy(
            update={
                "max_pages_per_scan": options["max_pages"],
                "llm_enabled": options["llm"],
                "llm_max_calls_per_scan": options["llm_calls"],
            }
        )
        result: ScanResult | None = None
        started: float | None = None
        client = self._active.get(scan_id, "")
        scan_dir = self.scan_dir(scan_id)
        try:
            async with self._semaphore:
                started = time.monotonic()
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
            if started is not None:
                self.worker_time.add(client, time.monotonic() - started)
            log.finished = True
            log.changed.set()
            self._active.pop(scan_id, None)
            try:
                self._settle_llm(scan_id, result)
            except Exception:  # never let bookkeeping crash the server
                logger.exception("Could not record LLM usage for scan %s", scan_id)
            self._forget_old_events()
            try:
                await asyncio.to_thread(self.prune_old_scans)
            except (OSError, sqlite3.Error):
                logger.exception("Could not delete old scans")

    def _hard_timeout(self) -> float:
        # crawl + audit are limited by scan_timeout_seconds; fix + verify get the same again.
        # The stages stop themselves at their deadlines; this is only the last resort.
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


def client_hash(client: str) -> str:
    """Pseudonymous key for a client IP, so the usage table holds no raw addresses."""
    return hashlib.sha256(f"accessagent-llm:{client}".encode()).hexdigest()[:16]


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _public_error(exc: BaseException) -> str:
    """A message that is safe to show to users (no paths, no secrets, no tracebacks)."""
    if isinstance(exc, TimeoutError):
        return "The scan took too long and was stopped."
    if isinstance(exc, UnsafeUrlError):
        return f"This address cannot be scanned: {exc.public}."
    if isinstance(exc, BrowserLaunchError):
        return "The browser could not be started on the server."
    return f"The scan failed ({type(exc).__name__})."
