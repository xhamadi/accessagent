"""Verifier: applies each fix to the live DOM of our own browser session and re-tests that issue.

Per page, the page is loaded once, every proposed fix is applied, and each issue is re-tested with
the agent that found it:

- axe issues: axe-core runs only the issue's rule, only on the fixed element
- keyboard issues: the keyboard agent walks the patched page again
- vision issues: the vision model looks at the patched elements again (one batched call)

``verified`` means the re-test passed, ``failed`` that the problem is still there, and
``unverifiable`` that the fix could not be applied or re-tested (element not found, no LLM left,
change needs a script edit). Fixes are never applied to the real website.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from playwright.async_api import BrowserContext
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page as PlaywrightPage

from accessagent.agents.fix_agent import template_key
from accessagent.agents.js_assets import page_function
from accessagent.agents.keyboard_agent import KeyboardAgent
from accessagent.agents.rule_auditor import inject_axe
from accessagent.agents.vision_auditor import VisionAuditor, VisionUnavailableError
from accessagent.isolated_world import page_eval
from accessagent.models import Fix, Issue

logger = logging.getLogger(__name__)

MARKER_PREFIX = "data-accessagent-fix-"


def marker(fix_id: str) -> str:
    """CSS selector of the element a fix targets (set by apply_patch.js)."""
    return f"[{MARKER_PREFIX}{fix_id}]"


PAGE_LEVEL_KEYBOARD_RULES = {
    "keyboard-trap",
    "keyboard-skip-link",
    "keyboard-focus-changes-context",
}
FOCUS_RULES = {"keyboard-focus-not-visible", "keyboard-focus-offscreen"}

_AXE_RECHECK_JS = """
async ([rule, selector]) => {
  const results = await axe.run(
    { include: [[selector]] },
    { runOnly: { type: 'rule', values: [rule] }, resultTypes: ['violations', 'incomplete'] },
  );
  const count = (list) => list.reduce((n, r) => n + r.nodes.length, 0);
  return { violations: count(results.violations), incomplete: count(results.incomplete) };
}
"""

Emit = Callable[[dict[str, Any]], None]


class Verifier:
    def __init__(
        self,
        context: BrowserContext,
        *,
        page_timeout_seconds: float,
        keyboard: KeyboardAgent | None,
        vision: VisionAuditor | None,
        emit: Emit | None = None,
    ) -> None:
        self.context = context
        self.timeout_ms = page_timeout_seconds * 1000
        self.keyboard = keyboard or KeyboardAgent(max_presses=250)
        self.vision = vision
        self.emit = emit or (lambda _event: None)
        self._patch_js = page_function("apply_patch.js", arg="args")

    async def verify(
        self, fixes: list[Fix], issues: list[Issue], *, deadline: float | None = None
    ) -> None:
        """Set ``status`` and ``verification_note`` on every proposed fix (in place).

        Pages not reached by ``deadline`` (monotonic) are not re-tested: their fixes are
        marked ``unverifiable``.
        """
        by_id = {issue.id: issue for issue in issues}
        # Template copies of the same fix are verified once, on the first page.
        groups: dict[tuple[str, str, str], list[Fix]] = defaultdict(list)
        for fix in fixes:
            issue = by_id.get(fix.issue_id)
            if issue is not None and fix.status == "proposed":
                groups[template_key(issue)].append(fix)
        firsts = [group[0] for group in groups.values()]
        by_page: dict[str, list[Fix]] = defaultdict(list)
        for fix in firsts:
            by_page[fix.page_url].append(fix)

        for index, (page_url, page_fixes) in enumerate(by_page.items(), start=1):
            if deadline is not None and time.monotonic() >= deadline:
                for fix in page_fixes:
                    _set(fix, "unverifiable", "scan time limit reached before the re-test")
                continue
            self.emit(
                {"type": "verify_page", "url": page_url, "index": index, "total": len(by_page)}
            )
            try:
                if deadline is None:
                    await self._verify_page(page_url, page_fixes, by_id)
                else:
                    # The whole page re-test (axe, vision, keyboard walk) within the stage
                    # deadline: key presses on a frozen page would otherwise wait for ever.
                    left = max(1.0, deadline - time.monotonic())
                    await asyncio.wait_for(self._verify_page(page_url, page_fixes, by_id), left)
            except (PlaywrightError, TimeoutError) as exc:
                reason = (str(exc).splitlines() or ["scan time limit reached"])[0][:120]
                note = f"page could not be re-tested ({reason})"
                for fix in page_fixes:
                    _set(fix, "unverifiable", note)

        for group in groups.values():
            first = group[0]
            for copy in group[1:]:
                copy.status = first.status
                copy.verification_note = (
                    f"Same markup as on {first.page_url}: {first.verification_note or first.status}"
                )

    async def _verify_page(self, page_url: str, fixes: list[Fix], issues: dict[str, Issue]) -> None:
        page = await self.context.new_page()
        try:
            await page.goto(page_url, timeout=self.timeout_ms)
            applied: list[Fix] = []
            for fix in fixes:
                issue = issues[fix.issue_id]
                result = await page_eval(
                    page,
                    self._patch_js,
                    {
                        "fixId": fix.id,
                        "target": issue.selector,
                        "ops": [op.model_dump() for op in fix.patch],
                    },
                )
                if not result.get("ok"):
                    _set(fix, "unverifiable", f"fix could not be applied: {result.get('error')}")
                elif not result.get("target_found") and issue.source != "keyboard":
                    _set(fix, "unverifiable", "the issue's element was not found on reload")
                else:
                    applied.append(fix)

            axe_fixes = [f for f in applied if issues[f.issue_id].source == "axe"]
            vision_fixes = [f for f in applied if issues[f.issue_id].source == "vision"]
            keyboard_fixes = [f for f in applied if issues[f.issue_id].source == "keyboard"]
            for fix in axe_fixes:
                await self._recheck_axe(page, fix, issues[fix.issue_id])
            if vision_fixes:
                await self._recheck_vision(page, vision_fixes, issues)
            if keyboard_fixes:  # last: it moves focus around the page
                await self._recheck_keyboard(page, page_url, keyboard_fixes, issues)
        finally:
            try:
                await asyncio.wait_for(page.close(), 10)
            except (PlaywrightError, TimeoutError):
                logger.warning("Could not close the re-test page for %s", page_url)

    async def _recheck_axe(self, page: PlaywrightPage, fix: Fix, issue: Issue) -> None:
        try:
            await inject_axe(page)
            counts = await page_eval(page, _AXE_RECHECK_JS, [issue.rule_id, marker(fix.id)])
        except PlaywrightError as exc:
            _set(fix, "unverifiable", f"axe re-check failed ({exc.message.splitlines()[0][:100]})")
            return
        if counts["violations"]:
            _set(fix, "failed", f"axe rule {issue.rule_id} still fails on the fixed element")
        elif counts["incomplete"]:
            _set(fix, "unverifiable", f"axe could not decide {issue.rule_id} (needs manual review)")
        else:
            _set(fix, "verified", f"axe rule {issue.rule_id} passes on the fixed element")

    async def _recheck_keyboard(
        self, page: PlaywrightPage, page_url: str, fixes: list[Fix], issues: dict[str, Issue]
    ) -> None:
        result = await self.keyboard.audit(page, page_url)
        remaining = {(i.rule_id, i.selector) for i in result.issues}
        remaining_rules = {i.rule_id for i in result.issues}
        for fix in fixes:
            issue = issues[fix.issue_id]
            if issue.rule_id in PAGE_LEVEL_KEYBOARD_RULES:
                still = issue.rule_id in remaining_rules
            else:
                # Focus fixes must leave the element both on screen and visibly focused.
                rules = FOCUS_RULES if issue.rule_id in FOCUS_RULES else {issue.rule_id}
                still = any((rule, issue.selector) in remaining for rule in rules)
            if still:
                _set(fix, "failed", "the keyboard agent still finds the problem")
            else:
                _set(fix, "verified", "the keyboard agent no longer finds the problem")

    async def _recheck_vision(
        self, page: PlaywrightPage, fixes: list[Fix], issues: dict[str, Issue]
    ) -> None:
        if self.vision is None:
            for fix in fixes:
                _set(fix, "unverifiable", "vision re-check needs the LLM (disabled or unavailable)")
            return
        try:
            verdicts = await self.vision.recheck(page, {f.id: marker(f.id) for f in fixes})
        except VisionUnavailableError as exc:
            self.vision = None
            for fix in fixes:
                _set(fix, "unverifiable", f"vision re-check unavailable ({exc})")
            return
        for fix in fixes:
            verdict = verdicts.get(fix.id)
            if verdict is None:
                _set(fix, "unverifiable", "the vision model did not re-check this element")
            elif verdict:
                _set(fix, "failed", "the vision model still sees the problem")
            else:
                _set(fix, "verified", "the vision model no longer sees the problem")


def _set(fix: Fix, status: str, note: str) -> None:
    fix.status = status  # type: ignore[assignment]
    fix.verification_note = note
