"""Public entry point for running a scan (used by the CLI and the web API).

The work itself is a LangGraph graph (:mod:`accessagent.agents.graph`):
crawl + audit (axe, vision, keyboard) -> merge duplicates -> fix -> verify -> report.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime
from pathlib import Path

from accessagent.agents.graph import SCAN_GRAPH, initial_state
from accessagent.config import Settings
from accessagent.crawler.url_safety import UnsafeUrlError, UrlSafetyChecker
from accessagent.crawler.urls import normalize_url
from accessagent.llm.base import LLMProvider
from accessagent.models import ScanResult
from accessagent.session import EventHandler, open_session

logger = logging.getLogger(__name__)


def new_scan_id() -> str:
    return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


async def run_scan(
    url: str,
    settings: Settings,
    *,
    max_pages: int | None = None,
    screenshot_dir: Path | None = None,
    screenshot_base: Path | None = None,
    llm_provider: LLMProvider | None = None,
    fix: bool = False,
    on_event: EventHandler | None = None,
    scan_id: str | None = None,
) -> ScanResult:
    """Scan ``url`` and return the result.

    - Screenshots go to ``screenshot_dir/<scan_id>/`` (if given and enabled); paths in the
      result are relative to ``screenshot_base`` so the JSON stays portable.
    - The vision auditor runs when ``settings.llm_enabled``; ``llm_provider`` replaces the
      provider from ``.env`` (tests pass a fake one). A missing or broken LLM configuration does
      not stop the scan: it is reported in ``ScanResult.llm.disabled_reason``.
    - ``fix=True`` adds the fix agent and the verifier.
    - ``on_event`` receives progress events (dicts with a ``type`` key).

    Raises :class:`UnsafeUrlError` if the start URL is not allowed.
    """
    start_url = normalize_url(url)
    if start_url is None:
        raise UnsafeUrlError(f"not a valid http(s) URL: {url!r}")
    checker = UrlSafetyChecker(allow_localhost=settings.allow_localhost)
    await checker.check_async(start_url)

    max_pages = min(max_pages or settings.max_pages_per_scan, settings.max_pages_per_scan)
    scan_id = scan_id or new_scan_id()
    shot_dir = screenshot_dir / scan_id if screenshot_dir and settings.save_screenshots else None
    if shot_dir is not None:
        shot_dir.mkdir(parents=True, exist_ok=True)

    state = initial_state(
        scan_id=scan_id,
        start_url=start_url,
        max_pages=max_pages,
        timeout_seconds=settings.scan_timeout_seconds,
        fix=fix,
        shot_dir=shot_dir,
    )
    async with open_session(
        settings,
        checker,
        llm_provider=llm_provider,
        screenshot_dir=shot_dir,
        screenshot_base=screenshot_base,
        on_event=on_event,
    ) as session:
        session.emit({"type": "scan_started", "scan_id": scan_id, "url": start_url})
        final = await SCAN_GRAPH.ainvoke(state, context=session)
        result: ScanResult = final["result"]
        session.emit({"type": "scan_finished", "scan_id": scan_id, "issues": len(result.issues)})
    return result


def save_result(result: ScanResult, path: Path) -> None:
    """Write the scan result as pretty-printed JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
