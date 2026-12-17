"""Keyboard agent: walks a page with the keyboard only and reports what blocks keyboard users.

Keys used: Tab and Shift+Tab to move focus, Escape to try to leave a trap. Enter is deliberately
not pressed: on a real site it follows links and submits forms (side effects such as sending a
newsletter sign-up), and traps are detectable without it.

Detected problems:
- keyboard trap: focus cycles inside a group and neither Shift+Tab nor Escape gets it out (2.1.2)
- focus not visible: nothing changes visually when an element receives focus (2.4.7)
- unreachable: visible, enabled interactive elements Tab never reaches (2.1.1)
- missing skip link with many tab stops before the main content (2.4.1)
- positive tabindex, which overrides the natural focus order (2.4.3)
- focus that navigates to another page (3.2.1)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page as PlaywrightPage

from accessagent.agents.js_assets import page_function
from accessagent.isolated_world import PageHungError, page_eval, press_key
from accessagent.models import Issue, Severity
from accessagent.wcag import WCAG22_AA, understanding_url

logger = logging.getLogger(__name__)

MAX_REPORTED_PER_TYPE = 15
MAX_FOCUS_ORDER = 200
SKIP_LINK_MIN_STOPS = 5
MAX_IFRAME_REPEATS = 30
MAX_TRAP_CYCLE = 25


@dataclass
class KeyboardResult:
    issues: list[Issue] = field(default_factory=list)
    focus_order: list[str] = field(default_factory=list)
    complete: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass
class _Stop:
    id: str
    selector: str
    html: str
    name: str
    in_viewport: bool
    indicator: bool | None


def _issue(
    page_url: str,
    rule_id: str,
    criterion: str,
    severity: Severity,
    selector: str,
    html: str,
    title: str,
    description: str,
) -> Issue:
    crit = WCAG22_AA[criterion]
    return Issue(
        id=Issue.make_id("keyboard", page_url, rule_id, selector),
        page_url=page_url,
        rule_id=rule_id,
        wcag_criteria=[crit.number],
        wcag_level=crit.level,
        severity=severity,
        selector=selector,
        html_snippet=html,
        title=title,
        description=description,
        help_url=understanding_url(crit.number),
        source="keyboard",
    )


class KeyboardAgent:
    def __init__(self, max_presses: int) -> None:
        self.max_presses = max_presses
        self._install_js = page_function("keyboard_probe.js")

    async def audit(self, page: PlaywrightPage, page_url: str) -> KeyboardResult:
        result = KeyboardResult()
        await page_eval(page, self._install_js)
        await page_eval(page, "() => window.__accessagentKb.setup()")
        start_href = await page_eval(page, "() => location.href")

        sequence: list[str] = []
        stops: dict[str, _Stop] = {}
        trap_start: str | None = None
        body_hits = 0
        end_hits = 0
        iframe_repeats = 0
        revisits = 0

        for _ in range(self.max_presses):
            info = await self._press(page, "Tab")
            # Ignore #fragment changes (scroll-spy scripts update the hash while focus moves).
            if info["href"].split("#", 1)[0] != start_href.split("#", 1)[0]:
                result.issues.append(self._context_change_issue(page_url, sequence, stops))
                result.notes.append("keyboard: focus changed the page; traversal stopped")
                result.focus_order = [stops[s].selector for s in sequence][:MAX_FOCUS_ORDER]
                return result
            if info["is_body"]:
                body_hits += 1
                if sequence:
                    end_hits += 1
                    # The walk starts at the top of the document, after elements with a
                    # positive tabindex (they come first in the Tab order). Wrap around once
                    # so they are visited too; the walk ends at the first stop.
                    if end_hits >= 2:
                        result.complete = True
                        break
                elif body_hits >= 3:
                    result.complete = True
                    break
                continue
            stop_id = info["id"]
            if info["is_iframe"] and sequence and sequence[-1] == stop_id:
                iframe_repeats += 1  # Tab is moving through the iframe's own content
                if iframe_repeats > MAX_IFRAME_REPEATS:
                    result.notes.append("keyboard: stopped inside an iframe")
                    break
                continue
            iframe_repeats = 0
            if stop_id in stops:
                if stop_id == sequence[0]:
                    result.complete = True  # wrapped around to the first stop
                    break
                cycle = sequence[sequence.index(stop_id) :]
                trap = await self._confirm_trap(page, cycle)
                if trap is not None:
                    trap_start = cycle[0]
                    result.issues.append(self._trap_issue(page_url, stops[cycle[0]], cycle, trap))
                    break
                revisits += 1
                if revisits > 3:
                    result.notes.append("keyboard: focus order loops; traversal stopped")
                    break
                continue
            stops[stop_id] = _Stop(
                id=stop_id,
                selector=info["selector"],
                html=info["html"],
                name=info["name"],
                in_viewport=info["in_viewport"],
                indicator=info["indicator"],
            )
            sequence.append(stop_id)
        else:
            result.notes.append(f"keyboard: stopped after {self.max_presses} Tab presses")

        result.focus_order = [stops[s].selector for s in sequence][:MAX_FOCUS_ORDER]
        result.issues.extend(self._focus_visibility_issues(page_url, [stops[s] for s in sequence]))

        if result.complete or trap_start is not None:
            unreached = await page_eval(
                page,
                "([ids, cutoff]) => window.__accessagentKb.unreached(ids, cutoff)",
                [sequence, trap_start],
            )
            result.issues.extend(self._unreachable_issues(page_url, unreached))

        if sequence:
            skip = await page_eval(
                page, "(ids) => window.__accessagentKb.skipLinkInfo(ids)", sequence[:60]
            )
            issue = self._skip_link_issue(page_url, skip)
            if issue is not None:
                result.issues.append(issue)

        positives = await page_eval(page, "() => window.__accessagentKb.positiveTabindex()")
        result.issues.extend(self._positive_tabindex_issues(page_url, positives))
        return result

    async def _press(self, page: PlaywrightPage, key: str) -> dict[str, Any]:
        await press_key(page, key)
        try:
            return await page_eval(page, "() => window.__accessagentKb.active()")
        except PageHungError:
            raise  # a frozen page is not a navigation: the caller must stop
        except PlaywrightError:
            # The page navigated (execution context destroyed) or the probe disappeared.
            return {"is_body": True, "href": "about:navigated"}

    async def _confirm_trap(self, page: PlaywrightPage, cycle: list[str]) -> str | None:
        """Return "hard" or "escape" if focus cannot leave ``cycle`` with Tab/Shift+Tab."""
        if len(cycle) > MAX_TRAP_CYCLE:
            return None
        members = set(cycle)

        async def stays_inside(key: str, presses: int) -> bool:
            for _ in range(presses):
                info = await self._press(page, key)
                if info["is_body"] or info.get("id") not in members:
                    return False
            return True

        if not await stays_inside("Tab", 2 * len(cycle) + 1):
            return None
        if not await stays_inside("Shift+Tab", 2 * len(cycle) + 1):
            return None
        await press_key(page, "Escape")
        if not await stays_inside("Tab", len(cycle) + 1):
            return "escape"
        return "hard"

    @staticmethod
    def _trap_issue(page_url: str, first: _Stop, cycle: list[str], kind: str) -> Issue:
        if kind == "hard":
            return _issue(
                page_url,
                "keyboard-trap",
                "2.1.2",
                Severity.CRITICAL,
                first.selector,
                first.html,
                "Keyboard trap",
                f"Focus cycles between {len(cycle)} element(s) and cannot leave with Tab, "
                "Shift+Tab or Escape. Keyboard users are stuck here.",
            )
        return _issue(
            page_url,
            "keyboard-trap",
            "2.1.2",
            Severity.MODERATE,
            first.selector,
            first.html,
            "Focus can only leave with Escape",
            f"Focus cycles between {len(cycle)} element(s); only Escape releases it. Make sure "
            "users are told how to leave, or let Tab move on.",
        )

    @staticmethod
    def _focus_visibility_issues(page_url: str, visited: list[_Stop]) -> list[Issue]:
        issues: list[Issue] = []
        for stop in visited:
            if len(issues) >= MAX_REPORTED_PER_TYPE:
                break
            rule = "keyboard-focus-not-visible"
            title = "Focus indicator is not visible"
            if stop.indicator is False:
                description = (
                    f"When '{stop.name or stop.selector}' receives keyboard focus nothing "
                    "changes visually (no outline, border, shadow or color change)."
                )
            elif not stop.in_viewport:
                rule = "keyboard-focus-offscreen"
                title = "Focused element is off screen"
                description = (
                    f"'{stop.name or stop.selector}' receives focus but stays outside the "
                    "visible area, so users cannot see where focus is."
                )
            else:
                continue
            issues.append(
                _issue(
                    page_url,
                    rule,
                    "2.4.7",
                    Severity.SERIOUS,
                    stop.selector,
                    stop.html,
                    title,
                    description,
                )
            )
        return issues

    @staticmethod
    def _unreachable_issues(page_url: str, unreached: list[dict[str, Any]]) -> list[Issue]:
        issues = []
        for item in unreached[:MAX_REPORTED_PER_TYPE]:
            label = item.get("name") or item["selector"]
            hint = (
                ' (tabindex="-1" removes it from the Tab order)'
                if item.get("tabindex") == "-1"
                else ""
            )
            issues.append(
                _issue(
                    page_url,
                    "keyboard-unreachable",
                    "2.1.1",
                    Severity.SERIOUS,
                    item["selector"],
                    item["html"],
                    "Interactive element cannot be reached by keyboard",
                    f"'{label}' is visible and interactive but Tab never reaches it{hint}.",
                )
            )
        return issues

    @staticmethod
    def _skip_link_issue(page_url: str, info: dict[str, Any]) -> Issue | None:
        if info.get("has_skip_link") or not info.get("has_main"):
            return None
        stops = int(info.get("stops_before_main", 0))
        if stops < SKIP_LINK_MIN_STOPS:
            return None
        return _issue(
            page_url,
            "keyboard-skip-link",
            "2.4.1",
            Severity.MODERATE,
            info.get("main_selector") or "body",
            info.get("main_html") or "",
            "No skip link to the main content",
            f"Keyboard users must press Tab {stops} times before reaching the main content and "
            "there is no 'Skip to main content' link at the start of the page.",
        )

    @staticmethod
    def _positive_tabindex_issues(page_url: str, items: list[dict[str, Any]]) -> list[Issue]:
        return [
            _issue(
                page_url,
                "keyboard-positive-tabindex",
                "2.4.3",
                Severity.MODERATE,
                item["selector"],
                item["html"],
                "Positive tabindex changes the focus order",
                f'tabindex="{item["tabindex"]}" moves this element ahead of the natural '
                "reading order, which usually makes the focus order illogical.",
            )
            for item in items[:MAX_REPORTED_PER_TYPE]
        ]

    @staticmethod
    def _context_change_issue(page_url: str, sequence: list[str], stops: dict[str, _Stop]) -> Issue:
        last = stops[sequence[-1]] if sequence else None
        return _issue(
            page_url,
            "keyboard-focus-changes-context",
            "3.2.1",
            Severity.CRITICAL,
            last.selector if last else "body",
            last.html if last else "",
            "Moving focus navigates away",
            "Pressing Tab caused the page to navigate. Receiving focus must not change context.",
        )
