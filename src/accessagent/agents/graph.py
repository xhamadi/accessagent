"""LangGraph orchestration of a scan.

::

    crawl_audit -> merge -> fix -> verify -> report
                        \\______________________/   (fix + verify only with fix=True)

``crawl_audit`` crawls the site and runs the axe, vision and keyboard agents on each page while
it is open (each page is downloaded once). ``merge`` removes duplicates reported by several
agents. ``fix`` writes a fix per issue, ``verify`` re-tests each fix in the browser and
``report`` assembles the :class:`ScanResult`. Nodes report progress through
:meth:`ScanSession.emit`, which the CLI and the web UI turn into live updates.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import aclosing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from accessagent.agents.fix_agent import FixAgent
from accessagent.agents.page_audit import process_page
from accessagent.agents.rule_auditor import axe_version
from accessagent.agents.verifier import Verifier
from accessagent.crawler.crawler import Crawler
from accessagent.models import Fix, Issue, Page, ScanResult, SkippedUrl
from accessagent.report.dedup import merge_duplicates
from accessagent.report.scoring import score_after_fixes, site_score
from accessagent.session import ScanSession

logger = logging.getLogger(__name__)


class ScanState(TypedDict, total=False):
    """Plain data passed between graph nodes."""

    scan_id: str
    start_url: str
    started_at: datetime
    deadline: float
    max_pages: int
    fix: bool
    shot_dir: Path | None
    pages: list[Page]
    issues: list[Issue]
    skipped: list[SkippedUrl]
    stop_reason: str
    duplicates_merged: int
    fixes: list[Fix]
    fix_deadline: float
    notes: list[str]
    result: ScanResult


async def crawl_audit(state: ScanState, runtime: Runtime[ScanSession]) -> dict[str, Any]:
    session = runtime.context
    session.emit({"type": "stage", "stage": "crawl_audit"})
    crawler = Crawler(
        session.context,
        session.http,
        session.checker,
        session.settings,
        max_pages=state["max_pages"],
        deadline=state["deadline"],
    )
    issues: list[Issue] = []
    pending: list[asyncio.Task[list[Issue]]] = []
    with session.timings.measure("stage.crawl_audit"):
        try:
            async with aclosing(crawler.crawl(state["start_url"])) as visits:
                async for visit in visits:
                    audit = await process_page(
                        visit, session, index=len(crawler.pages), shot_dir=state.get("shot_dir")
                    )
                    issues.extend(audit.issues)
                    if audit.pending_vision is not None:
                        pending.append(audit.pending_vision)
            with session.timings.measure("vision_wait_after_crawl"):
                issues.extend(await _collect_vision(pending, state["deadline"]))
        finally:
            for task in pending:
                task.cancel()
    return {
        "pages": crawler.pages,
        "issues": issues,
        "skipped": crawler.skipped,
        "stop_reason": crawler.stop_reason,
    }


async def _collect_vision(tasks: list[asyncio.Task[list[Issue]]], deadline: float) -> list[Issue]:
    """Wait for background vision results, at most until the scan deadline."""
    if not tasks:
        return []
    remaining = max(1.0, deadline - time.monotonic())
    done, not_done = await asyncio.wait(tasks, timeout=remaining)
    for task in not_done:
        task.cancel()
    if not_done:
        logger.warning("Scan time limit: %d pages without vision results", len(not_done))
    issues: list[Issue] = []
    for task in done:
        if not task.cancelled() and task.exception() is None:
            issues.extend(task.result())
        elif not task.cancelled():
            logger.warning("Vision task failed: %s", task.exception())
    return issues


async def merge(state: ScanState, runtime: Runtime[ScanSession]) -> dict[str, Any]:
    runtime.context.emit({"type": "stage", "stage": "merge"})
    issues, merged = merge_duplicates(state.get("issues", []))
    return {"issues": issues, "duplicates_merged": merged}


async def fix(state: ScanState, runtime: Runtime[ScanSession]) -> dict[str, Any]:
    session = runtime.context
    session.emit({"type": "stage", "stage": "fix"})
    agent = FixAgent(session.settings, session.context, session.agents.client, emit=session.emit)
    # Fixing and re-testing together get the scan time limit again (documented in SECURITY.md).
    fix_deadline = time.monotonic() + session.settings.scan_timeout_seconds
    with session.timings.measure("stage.fix"):
        run = await agent.run(state.get("issues", []), deadline=fix_deadline)
    session.emit({"type": "fixes_proposed", "count": len(run.fixes), "not_fixed": run.not_fixed})
    return {
        "fixes": run.fixes,
        "notes": [*state.get("notes", []), *run.notes],
        "fix_deadline": fix_deadline,
    }


async def verify(state: ScanState, runtime: Runtime[ScanSession]) -> dict[str, Any]:
    session = runtime.context
    session.emit({"type": "stage", "stage": "verify"})
    fixes = state.get("fixes", [])
    verifier = Verifier(
        session.context,
        page_timeout_seconds=session.settings.page_timeout_seconds,
        keyboard=session.agents.keyboard,
        vision=session.agents.vision,
        emit=session.emit,
    )
    with session.timings.measure("stage.verify"):
        await verifier.verify(fixes, state.get("issues", []), deadline=state.get("fix_deadline"))
    return {"fixes": fixes}


async def report(state: ScanState, runtime: Runtime[ScanSession]) -> dict[str, Any]:
    session = runtime.context
    session.emit({"type": "stage", "stage": "report"})
    result = ScanResult(
        scan_id=state["scan_id"],
        target_url=state["start_url"],
        started_at=state["started_at"],
        finished_at=datetime.now(UTC),
        stop_reason=state.get("stop_reason", "completed"),  # type: ignore[arg-type]
        max_pages=state["max_pages"],
        browser=session.browser_name,
        axe_version=axe_version(),
        pages=state.get("pages", []),
        issues=state.get("issues", []),
        skipped=state.get("skipped", []),
        blocked_requests=session.guard.blocked,
        agents=[*session.agents.names, *(["fix"] if state.get("fix") else [])],
        llm=session.agents.llm_usage(),
        duplicates_merged=state.get("duplicates_merged", 0),
        fixes=state.get("fixes", []),
        notes=[
            *(w for p in state.get("pages", []) for w in p.warnings),
            *state.get("notes", []),
            *session.guard.notes(),
        ],
    )
    timings = session.timings.snapshot()
    pages_load = sum(p.load_time_ms or 0 for p in result.pages) / 1000
    result.timings = {"page_load": round(pages_load, 2), **timings}
    if result.llm is not None:
        result.timings["llm_wait"] = result.llm.wait_seconds
        result.timings["llm_backoff"] = result.llm.backoff_seconds
    result.score = site_score(result.pages, result.issues)
    if result.fixes:
        result.score_after_fixes = score_after_fixes(result.pages, result.issues, result.fixes)
    return {"result": result}


def _after_merge(state: ScanState) -> str:
    return "fix" if state.get("fix") else "report"


def build_graph():
    """Compile the scan graph (context: :class:`ScanSession`)."""
    graph = StateGraph(ScanState, context_schema=ScanSession)
    graph.add_node("crawl_audit", crawl_audit)
    graph.add_node("merge", merge)
    graph.add_node("fix", fix)
    graph.add_node("verify", verify)
    graph.add_node("report", report)
    graph.add_edge(START, "crawl_audit")
    graph.add_edge("crawl_audit", "merge")
    graph.add_conditional_edges("merge", _after_merge, {"fix": "fix", "report": "report"})
    graph.add_edge("fix", "verify")
    graph.add_edge("verify", "report")
    graph.add_edge("report", END)
    return graph.compile()


SCAN_GRAPH = build_graph()


def initial_state(
    *,
    scan_id: str,
    start_url: str,
    max_pages: int,
    timeout_seconds: float,
    fix: bool,
    shot_dir: Path | None,
) -> ScanState:
    return ScanState(
        scan_id=scan_id,
        start_url=start_url,
        started_at=datetime.now(UTC),
        deadline=time.monotonic() + timeout_seconds,
        max_pages=max_pages,
        fix=fix,
        shot_dir=shot_dir,
        notes=[],
    )
