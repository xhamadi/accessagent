"""Runs a complete scan: crawl the site, then audit each page with every enabled agent.

Per page: axe-core rules -> full-page screenshot -> vision auditor (LLM) -> keyboard agent.
The keyboard agent runs last because it moves focus and may navigate away.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
from playwright.async_api import Error, async_playwright

from accessagent.agents.imaging import ImageShrinker
from accessagent.agents.keyboard_agent import KeyboardAgent
from accessagent.agents.rule_auditor import audit_page, axe_version
from accessagent.agents.vision_auditor import VisionAuditor, VisionUnavailableError
from accessagent.browser import RequestGuard, launch_browser, new_context
from accessagent.config import Settings
from accessagent.crawler.crawler import Crawler, VisitedPage
from accessagent.crawler.url_safety import UnsafeUrlError, UrlSafetyChecker
from accessagent.crawler.urls import normalize_url
from accessagent.llm.base import LLMConfigError, LLMProvider
from accessagent.llm.client import LLMClient
from accessagent.llm.factory import create_client
from accessagent.models import Issue, LLMUsage, ScanResult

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
    llm_provider: LLMProvider | None = None,
) -> ScanResult:
    """Scan ``url`` and return the result.

    Screenshots are written to ``screenshot_dir/<scan_id>/`` (if given and enabled). Their paths
    in the result are relative to ``screenshot_base`` when given, so the JSON stays portable.

    The vision auditor runs when ``settings.llm_enabled``; ``llm_provider`` replaces the provider
    configured in ``.env`` (tests pass a fake one). A missing or broken LLM configuration does
    not stop the scan: it is reported in ``ScanResult.llm.disabled_reason``.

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
    agents = _Agents.create(settings, llm_provider)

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
            agents.attach(context, shot_dir, screenshot_base)
            async with aclosing(crawler.crawl(start_url)) as visits:
                async for visit in visits:
                    issues.extend(
                        await _process_page(
                            visit,
                            settings,
                            shot_dir,
                            screenshot_base,
                            agents,
                            index=len(crawler.pages),
                        )
                    )
            await agents.close()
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
        agents=agents.names,
        llm=agents.llm_usage(),
    )


@dataclass
class _Agents:
    """The optional agents of one scan and their shared state."""

    keyboard: KeyboardAgent | None
    client: LLMClient | None
    settings: Settings
    llm_disabled_reason: str | None = None
    vision: VisionAuditor | None = None
    shrinker: ImageShrinker | None = None
    names: list[str] = field(default_factory=list)

    @classmethod
    def create(cls, settings: Settings, provider: LLMProvider | None) -> _Agents:
        client: LLMClient | None = None
        reason: str | None = None
        if settings.llm_enabled:
            try:
                client = create_client(settings, provider)
                client.provider.model_for("vision")  # fail early on a missing model name
            except LLMConfigError as exc:
                reason = str(exc)
                client = None
                logger.warning("Vision auditor disabled: %s", exc)
        keyboard = (
            KeyboardAgent(settings.keyboard_max_tab_presses) if settings.keyboard_enabled else None
        )
        agents = cls(
            keyboard=keyboard, client=client, settings=settings, llm_disabled_reason=reason
        )
        agents.names = ["axe"]
        if client is not None:
            agents.names.append("vision")
        if keyboard is not None:
            agents.names.append("keyboard")
        return agents

    def attach(self, context, evidence_root: Path | None, evidence_base: Path | None) -> None:
        if self.client is None:
            return
        self.shrinker = ImageShrinker(context)
        self.vision = VisionAuditor(
            self.client,
            self.settings,
            self.shrinker,
            evidence_dir=evidence_root / "vision" if evidence_root else None,
            evidence_base=evidence_base,
        )

    def disable_vision(self, reason: str) -> None:
        self.vision = None
        self.llm_disabled_reason = reason
        logger.warning("Vision auditor stopped: %s", reason)

    async def close(self) -> None:
        if self.shrinker is not None:
            await self.shrinker.close()

    def llm_usage(self) -> LLMUsage | None:
        if self.client is not None:
            usage = self.client.usage()
            usage.disabled_reason = self.llm_disabled_reason
            return usage
        if self.llm_disabled_reason is not None:
            return LLMUsage(
                provider=self.settings.llm_provider, disabled_reason=self.llm_disabled_reason
            )
        return None


async def _process_page(
    visit: VisitedPage,
    settings: Settings,
    screenshot_dir: Path | None,
    screenshot_base: Path | None,
    agents: _Agents,
    *,
    index: int,
) -> list[Issue]:
    """Audit one open page with every agent. Errors are recorded on the page, never raised."""
    record = visit.record
    page_url = record.final_url or record.url
    step_timeout = settings.page_timeout_seconds * 2
    issues: list[Issue] = []
    try:
        result = await asyncio.wait_for(audit_page(visit.page, page_url), step_timeout)
        issues.extend(result.issues)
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

    if agents.vision is not None:
        axe_selectors = [i.selector for i in issues if i.source == "axe" and i.selector]
        # LLM calls can wait for rate-limit backoff, so allow more time than one page load.
        vision_timeout = step_timeout + settings.llm_timeout_seconds * 3
        try:
            vision = await asyncio.wait_for(
                agents.vision.audit(
                    visit.page, page_url, axe_selectors=axe_selectors, page_index=index
                ),
                vision_timeout,
            )
            issues.extend(vision.issues)
            record.vision_elements_reviewed = vision.reviewed
            record.agent_errors.extend(vision.notes)
        except VisionUnavailableError as exc:
            agents.disable_vision(str(exc))
            record.agent_errors.append(f"vision: disabled ({exc})")
        except (Error, TimeoutError) as exc:
            record.agent_errors.append(f"vision: failed ({_short(exc)})")
            logger.warning("Vision audit failed on %s: %s", page_url, _short(exc))

    if agents.keyboard is not None:
        try:
            keyboard = await asyncio.wait_for(
                agents.keyboard.audit(visit.page, page_url), step_timeout * 2
            )
            issues.extend(keyboard.issues)
            record.focus_order = keyboard.focus_order
            record.keyboard_traversal_complete = keyboard.complete
            record.agent_errors.extend(keyboard.notes)
        except (Error, TimeoutError) as exc:
            record.agent_errors.append(f"keyboard: failed ({_short(exc)})")
            logger.warning("Keyboard audit failed on %s: %s", page_url, _short(exc))

    record.issue_count = len(issues)
    logger.info("Scanned %s: %d issues", page_url, len(issues))
    return issues


def _short(exc: BaseException) -> str:
    text = getattr(exc, "message", None) or str(exc) or type(exc).__name__
    return text.splitlines()[0]


def save_result(result: ScanResult, path: Path) -> None:
    """Write the scan result as pretty-printed JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
