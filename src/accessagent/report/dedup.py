"""Merge issues that several agents reported for the same element and criterion."""

from __future__ import annotations

from accessagent.models import Issue

SOURCE_ORDER = {"axe": 0, "keyboard": 1, "vision": 2}


def dedup_key(issue: Issue) -> tuple[str, str, str]:
    return (issue.page_url, issue.selector, issue.wcag_criterion or issue.rule_id)


def merge_duplicates(issues: list[Issue]) -> tuple[list[Issue], int]:
    """Merge reports of the same problem by different agents; return (issues, number merged).

    Issues are grouped by (page, element, WCAG criterion). In a group, the source of the most
    severe issue wins (deterministic sources win ties); all its issues are kept, because one agent
    can report different rules for the same element. Issues from other agents are dropped and
    listed in ``also_found_by`` of the kept issue. Order is preserved.
    """
    groups: dict[tuple[str, str, str], list[Issue]] = {}
    for issue in issues:
        groups.setdefault(dedup_key(issue), []).append(issue)
    replace: dict[str, Issue] = {}
    drop: set[str] = set()
    for group in groups.values():
        best = min(group, key=lambda i: (i.severity.rank, SOURCE_ORDER.get(i.source, 9)))
        others = sorted({i.source for i in group if i.source != best.source})
        if not others:
            continue
        for issue in group:
            if issue.source != best.source:
                drop.add(issue.id)
        replace[best.id] = best.model_copy(update={"also_found_by": others})
    merged = [replace.get(i.id, i) for i in issues if i.id not in drop]
    return merged, len(issues) - len(merged)
