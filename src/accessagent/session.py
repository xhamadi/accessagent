"""Shared resources of one scan: browser, request guard, HTTP client, LLM client and agents.

The LangGraph state holds only plain data; everything with a lifetime (browser, network clients)
lives in a :class:`ScanSession` that the graph nodes receive as their runtime context.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from playwright.async_api import Browser, BrowserContext, async_playwright

from accessagent.agents.imaging import ImageShrinker
from accessagent.agents.keyboard_agent import KeyboardAgent
from accessagent.agents.vision_auditor import VisionAuditor
from accessagent.browser import GuardLimits, RequestGuard, launch_browser, new_context
from accessagent.config import Settings
from accessagent.crawler.url_safety import UrlSafetyChecker
from accessagent.isolated_world import script_timeout
from accessagent.llm.base import LLMConfigError, LLMProvider
from accessagent.llm.client import LLMClient
from accessagent.llm.factory import create_client
from accessagent.models import LLMUsage
from accessagent.timing import Timings

logger = logging.getLogger(__name__)

Event = dict[str, Any]
EventHandler = Callable[[Event], None]


@dataclass
class AgentSet:
    """The optional agents of one scan and their shared state."""

    settings: Settings
    keyboard: KeyboardAgent | None = None
    client: LLMClient | None = None
    vision: VisionAuditor | None = None
    shrinker: ImageShrinker | None = None
    llm_disabled_reason: str | None = None
    names: list[str] = field(default_factory=list)

    @classmethod
    def create(cls, settings: Settings, provider: LLMProvider | None) -> AgentSet:
        agents = cls(settings=settings)
        if settings.llm_enabled:
            try:
                client = create_client(settings, provider)
                client.provider.model_for("vision")  # fail early on a missing model name
                agents.client = client
            except LLMConfigError as exc:
                agents.llm_disabled_reason = str(exc)
                logger.warning("Vision auditor disabled: %s", exc)
        if settings.keyboard_enabled:
            agents.keyboard = KeyboardAgent(settings.keyboard_max_tab_presses)
        agents.names = ["axe"]
        if agents.client is not None:
            agents.names.append("vision")
        if agents.keyboard is not None:
            agents.names.append("keyboard")
        return agents

    def attach(
        self, context: BrowserContext, evidence_root: Path | None, evidence_base: Path | None
    ) -> None:
        self.shrinker = ImageShrinker(context)  # also used for evidence crops
        if self.client is None:
            return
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


@dataclass
class ScanSession:
    settings: Settings
    checker: UrlSafetyChecker
    browser: Browser
    context: BrowserContext
    guard: RequestGuard
    http: httpx.AsyncClient
    agents: AgentSet
    browser_name: str
    screenshot_dir: Path | None = None
    screenshot_base: Path | None = None
    on_event: EventHandler | None = None
    timings: Timings = field(default_factory=Timings)

    def emit(self, event: Event) -> None:
        """Send a progress event to the listener (CLI, web UI). Never raises."""
        if self.on_event is None:
            return
        try:
            self.on_event(event)
        except Exception:  # a broken listener must not break the scan
            logger.exception("Progress listener failed")


@asynccontextmanager
async def open_session(
    settings: Settings,
    checker: UrlSafetyChecker,
    *,
    llm_provider: LLMProvider | None = None,
    screenshot_dir: Path | None = None,
    screenshot_base: Path | None = None,
    on_event: EventHandler | None = None,
) -> AsyncIterator[ScanSession]:
    """Launch the browser and agents for one scan and close everything afterwards."""
    timings = Timings()
    agents = AgentSet.create(settings, llm_provider)
    # Our page scripts get as long as one audit step; a page that hangs is then skipped.
    timeout_token = script_timeout.set(settings.page_timeout_seconds * 2)
    async with (
        async_playwright() as playwright,
        httpx.AsyncClient(
            timeout=settings.page_timeout_seconds,
            headers={"User-Agent": settings.user_agent},
            trust_env=False,
        ) as http,
    ):
        with timings.measure("browser_start"):
            browser = await launch_browser(playwright, settings)
        guard: RequestGuard | None = None
        try:
            with timings.measure("browser_start"):
                context = await new_context(browser, settings)
                guard = RequestGuard(
                    checker,
                    timeout_ms=settings.page_timeout_seconds * 1000,
                    limits=GuardLimits.from_settings(settings),
                )
                await guard.install(context)
                agents.attach(context, screenshot_dir, screenshot_base)
            yield ScanSession(
                settings=settings,
                checker=checker,
                browser=browser,
                context=context,
                guard=guard,
                http=http,
                agents=agents,
                browser_name=f"{settings.browser_channel or 'chromium'} {browser.version}",
                screenshot_dir=screenshot_dir,
                screenshot_base=screenshot_base,
                on_event=on_event,
                timings=timings,
            )
            await agents.close()
        finally:
            await browser.close()
            if guard is not None:
                await guard.close()
            script_timeout.reset(timeout_token)
