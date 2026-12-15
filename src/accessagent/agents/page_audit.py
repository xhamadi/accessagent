"""Audit one open page with every enabled agent: axe-core, screenshot, vision, keyboard.

The agents run while the crawler has the page open, so each page is downloaded only once.
Browser steps run one after another: the keyboard agent moves focus and may navigate, and
screenshots need a stable page. The vision auditor first crops its candidates (browser), then
asks the LLM in a background task, so slow LLM answers overlap with the browser work on this
and the following pages. Errors are recorded on the page, never raised.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from playwright.async_api import Error

from accessagent.agents.imaging import crop_regions, selector_boxes
from accessagent.agents.rule_auditor import audit_page
from accessagent.agents.untrusted import injection_note, scan_page_for_injection
from accessagent.agents.vision_auditor import VisionPlan, VisionUnavailableError
from accessagent.crawler.crawler import VisitedPage
from accessagent.models import Issue, Page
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
) -> PageAudit:
    """Run all agents on one loaded page. Vision LLM calls continue in the background."""
    settings = session.settings
    agents = session.agents
    record = visit.record
    page_url = record.final_url or record.url
    step_timeout = settings.page_timeout_seconds * 2
    issues: list[Issue] = []
    timings = session.timings
    session.emit({"type": "page_started", "url": page_url, "index": index})

    try:
        with timings.measure("axe"):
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
            with timings.measure("screenshot"):
                await asyncio.wait_for(
                    visit.page.screenshot(path=path, full_page=True), step_timeout
                )
            base = session.screenshot_base
            record.screenshot_path = (path.relative_to(base) if base else path).as_posix()
        except (Error, TimeoutError, ValueError) as exc:
            logger.warning("Screenshot failed on %s: %s", page_url, short_error(exc))

    if agents.client is not None:
        try:
            quote = await asyncio.wait_for(scan_page_for_injection(visit.page), step_timeout)
        except (Error, TimeoutError) as exc:
            logger.warning("Prompt-injection check failed on %s: %s", page_url, short_error(exc))
        else:
            if quote:
                record.warnings.append(injection_note(page_url, quote))
                logger.warning("Possible prompt injection on %s", page_url)

    pending: asyncio.Task[list[Issue]] | None = None
    if agents.vision is not None:
        axe_selectors = [i.selector for i in issues if i.source == "axe" and i.selector]
        try:
            with timings.measure("vision_prepare"):
                plan = await asyncio.wait_for(
                    agents.vision.prepare(
                        visit.page, page_url, axe_selectors=axe_selectors, page_index=index
                    ),
                    step_timeout,
                )
        except (Error, TimeoutError) as exc:
            record.agent_errors.append(f"vision: failed ({short_error(exc)})")
            logger.warning("Vision audit failed on %s: %s", page_url, short_error(exc))
        else:
            if plan.batches:
                # The LLM calls need no browser: run them while the keyboard agent works and
                # the crawler loads the next pages. The graph waits for them at the end.
                pending = asyncio.create_task(judge_page(plan, session, record))

    if agents.keyboard is not None:
        try:
            with timings.measure("keyboard"):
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
        with timings.measure("evidence"):
            await _save_evidence(visit, session, issues, shot_dir, index)

    record.issue_count += len(issues)
    session.emit({"type": "page_done", "url": page_url, "index": index, "issues": len(issues)})
    logger.info("Scanned %s: %d issues", page_url, len(issues))
    return PageAudit(issues, pending)


@dataclass
class PageAudit:
    """Issues found while the page was open, plus vision results still on their way."""

    issues: list[Issue]
    pending_vision: asyncio.Task[list[Issue]] | None = None


async def judge_page(plan: VisionPlan, session: ScanSession, record: Page) -> list[Issue]:
    """Run the vision LLM for a prepared page and record the outcome on the page."""
    agents = session.agents
    vision = agents.vision
    if vision is None:  # switched off by an earlier page (quota, repeated failures)
        record.agent_errors.append("vision: skipped (vision stopped earlier in the scan)")
        return []
    settings = session.settings
    # Each batch may wait for retries; never longer than this per page.
    per_batch = settings.llm_timeout_seconds * (settings.llm_max_retries + 1) + 30
    try:
        with session.timings.measure("vision_llm"):
            result = await asyncio.wait_for(vision.judge(plan), per_batch * len(plan.batches))
    except VisionUnavailableError as exc:
        agents.disable_vision(str(exc))
        record.agent_errors.append(f"vision: stopped ({exc})")
        return []
    except TimeoutError:
        record.agent_errors.append("vision: timed out")
        logger.warning("Vision audit timed out on %s", plan.page_url)
        return []
    record.vision_elements_reviewed += result.reviewed
    record.agent_errors.extend(result.notes)
    record.issue_count += len(result.issues)
    session.emit(
        {
            "type": "agent_done",
            "agent": "vision",
            "url": plan.page_url,
            "issues": len(result.issues),
        }
    )
    return result.issues


MAX_EVIDENCE_PER_PAGE = 40


async def _save_evidence(
    visit: VisitedPage, session: ScanSession, issues: list[Issue], shot_dir, index: int
) -> None:
    """Save a small crop of each issue's element (vision issues already have one).

    All crops come from one full-page screenshot (see :func:`crop_regions`).
    """
    settings = session.settings
    shrinker = session.agents.shrinker
    base = session.screenshot_base
    wanted = [i for i in issues if i.evidence_path is None][:MAX_EVIDENCE_PER_PAGE]
    try:
        boxes = await asyncio.wait_for(
            selector_boxes(visit.page, [i.selector for i in wanted]), settings.page_timeout_seconds
        )
        found = [(issue, box) for issue, box in zip(wanted, boxes, strict=True) if box]
        crops = await asyncio.wait_for(
            crop_regions(
                visit.page,
                [(box, (16.0, 12.0)) for _, box in found],
                shrinker,  # type: ignore[arg-type]
                max_px=settings.vision_image_max_px,
                quality=settings.vision_jpeg_quality,
            ),
            settings.page_timeout_seconds,
        )
    except (Error, TimeoutError) as exc:
        logger.debug("No evidence crops for %s: %s", visit.record.url, short_error(exc))
        return
    folder = shot_dir / "evidence"
    for (issue, _), data in zip(found, crops, strict=True):
        if not data:
            continue
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{index:03d}-{issue.id}.jpg"
        path.write_bytes(data)
        issue.evidence_path = (path.relative_to(base) if base else path).as_posix()
