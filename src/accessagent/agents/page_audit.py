"""Audit one open page with every enabled agent: axe-core, screenshot, vision, keyboard.

The agents run while the crawler has the page open, so each page is downloaded only once.
They run one after another (not in parallel): the keyboard agent moves focus and may navigate,
and screenshots need a stable page. Errors are recorded on the page, never raised.
"""

from __future__ import annotations

import asyncio
import logging
import re

from playwright.async_api import Error

from accessagent.agents.imaging import crop_selector
from accessagent.agents.rule_auditor import audit_page
from accessagent.agents.vision_auditor import VisionUnavailableError
from accessagent.crawler.crawler import VisitedPage
from accessagent.models import Issue
from accessagent.session import ScanSession

logger = logging.getLogger(__name__)


def slug(url: str, max_len: int = 60) -> str:
    text = re.sub(r"[^a-zA-Z0-9]+", "-", url.split("://", 1)[-1]).strip("-").lower()
    return text[:max_len] or "page"


def short_error(exc: BaseException) -> str:
    text = getattr(exc, "message", None) or str(exc) or type(exc).__name__
    return text.splitlines()[0]


async def process_page(
    visit: VisitedPage, session: ScanSession, *, index: int, shot_dir
) -> list[Issue]:
    """Run all agents on one loaded page and return its issues."""
    settings = session.settings
    agents = session.agents
    record = visit.record
    page_url = record.final_url or record.url
    step_timeout = settings.page_timeout_seconds * 2
    issues: list[Issue] = []
    session.emit({"type": "page_started", "url": page_url, "index": index})

    try:
        result = await asyncio.wait_for(audit_page(visit.page, page_url), step_timeout)
        issues.extend(result.issues)
        record.needs_review_count = result.needs_review
    except (Error, TimeoutError) as exc:
        record.error = f"axe audit failed: {short_error(exc)}"
        logger.warning("axe audit failed on %s: %s", page_url, short_error(exc))
    session.emit({"type": "agent_done", "agent": "axe", "url": page_url, "issues": len(issues)})

    if shot_dir is not None:
        path = shot_dir / f"{index:03d}-{slug(page_url)}.png"
        try:
            await asyncio.wait_for(visit.page.screenshot(path=path, full_page=True), step_timeout)
            base = session.screenshot_base
            record.screenshot_path = (path.relative_to(base) if base else path).as_posix()
        except (Error, TimeoutError, ValueError) as exc:
            logger.warning("Screenshot failed on %s: %s", page_url, short_error(exc))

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
            session.emit(
                {
                    "type": "agent_done",
                    "agent": "vision",
                    "url": page_url,
                    "issues": len(vision.issues),
                }
            )
        except VisionUnavailableError as exc:
            agents.disable_vision(str(exc))
            record.agent_errors.append(f"vision: disabled ({exc})")
        except (Error, TimeoutError) as exc:
            record.agent_errors.append(f"vision: failed ({short_error(exc)})")
            logger.warning("Vision audit failed on %s: %s", page_url, short_error(exc))

    if agents.keyboard is not None:
        try:
            keyboard = await asyncio.wait_for(
                agents.keyboard.audit(visit.page, page_url), step_timeout * 2
            )
            issues.extend(keyboard.issues)
            record.focus_order = keyboard.focus_order
            record.keyboard_traversal_complete = keyboard.complete
            record.agent_errors.extend(keyboard.notes)
            session.emit(
                {
                    "type": "agent_done",
                    "agent": "keyboard",
                    "url": page_url,
                    "issues": len(keyboard.issues),
                }
            )
        except (Error, TimeoutError) as exc:
            record.agent_errors.append(f"keyboard: failed ({short_error(exc)})")
            logger.warning("Keyboard audit failed on %s: %s", page_url, short_error(exc))

    if shot_dir is not None and agents.shrinker is not None:
        await _save_evidence(visit, session, issues, shot_dir, index)

    record.issue_count = len(issues)
    session.emit({"type": "page_done", "url": page_url, "index": index, "issues": len(issues)})
    logger.info("Scanned %s: %d issues", page_url, len(issues))
    return issues


MAX_EVIDENCE_PER_PAGE = 40


async def _save_evidence(
    visit: VisitedPage, session: ScanSession, issues: list[Issue], shot_dir, index: int
) -> None:
    """Save a small crop of each issue's element (vision issues already have one)."""
    settings = session.settings
    shrinker = session.agents.shrinker
    base = session.screenshot_base
    folder = shot_dir / "evidence"
    saved = 0
    for issue in issues:
        if issue.evidence_path is not None or saved >= MAX_EVIDENCE_PER_PAGE:
            continue
        try:
            data = await asyncio.wait_for(
                crop_selector(
                    visit.page,
                    issue.selector,
                    shrinker,  # type: ignore[arg-type]
                    max_px=settings.vision_image_max_px,
                    quality=settings.vision_jpeg_quality,
                ),
                settings.page_timeout_seconds,
            )
        except (Error, TimeoutError) as exc:
            logger.debug("No evidence crop for %s: %s", issue.selector, short_error(exc))
            continue
        if not data:
            continue
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{index:03d}-{issue.id}.jpg"
        path.write_bytes(data)
        issue.evidence_path = (path.relative_to(base) if base else path).as_posix()
        saved += 1
