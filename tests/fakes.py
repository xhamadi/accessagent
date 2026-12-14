"""Fake LLM providers for tests (no network, deterministic)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from accessagent.llm.base import LLMRequest, ModelKind

_ELEMENTS = re.compile(r"<elements>\s*(.*?)\s*</elements>", re.DOTALL)
_ISSUES = re.compile(r"<issues>\s*(.*?)\s*</issues>", re.DOTALL)
FILE_NAME = re.compile(r"\.(jpe?g|png|gif|svg)$", re.IGNORECASE)


def elements_in(prompt: str) -> list[dict]:
    """The element list the vision auditor put in a prompt."""
    match = _ELEMENTS.search(prompt)
    return json.loads(match.group(1)) if match else []


def issues_in(prompt: str) -> list[dict]:
    """The issue list the fix agent put in a prompt."""
    match = _ISSUES.search(prompt)
    return json.loads(match.group(1)) if match else []


FIX_TEXT = {
    "a": {"text": "Read how we grow our apples"},
    "img": {"attributes": [{"name": "alt", "value": "Apple tree with red apples"}]},
    "button": {"attributes": [{"name": "aria-label", "value": "Send message"}]},
}


def fake_fixes(request: LLMRequest) -> str:
    """Fix proposals like a sensible model would make."""
    fixes = []
    for issue in issues_in(request.prompt):
        proposal = FIX_TEXT.get(issue.get("tag") or "")
        fixes.append(
            {"ref": issue["ref"], "can_fix": proposal is not None, "explanation": "Fake fix."}
            | (proposal or {})
        )
    return json.dumps({"fixes": fixes})


def rule_based_verdicts(request: LLMRequest) -> str:
    """Answers like a sensible vision model would for the fixture site's seeded bugs.

    Also answers fix requests (prompts with an <issues> block), so one fake serves a whole scan.
    """
    if "<issues>" in request.prompt:
        return fake_fixes(request)
    verdicts = []
    for element in elements_in(request.prompt):
        issue: tuple[str, str] | None = None
        kind = element["kind"]
        if kind == "image" and FILE_NAME.search(element.get("alt") or ""):
            issue = ("1.1.1", "Alt text is a file name.")
        elif kind == "link" and element.get("name", "").strip().lower() == "click here":
            issue = ("2.4.4", "Link text 'click here' does not describe the target.")
        elif kind == "text_over_image" and element.get("color") != "rgb(255, 255, 255)":
            issue = ("1.4.3", "Pale text over a pale image.")
        verdicts.append(
            {
                "element_id": element["element_id"],
                "is_issue": issue is not None,
                "wcag_criterion": issue[0] if issue else None,
                "severity": "serious" if issue else None,
                "confidence": 0.9,
                "explanation": issue[1] if issue else "",
            }
        )
    return json.dumps({"verdicts": verdicts})


@dataclass
class FakeProvider:
    """Records every request and answers with ``responder`` (or a queue of answers)."""

    responder: Callable[[LLMRequest], str] = rule_based_verdicts
    answers: list[str | Exception] = field(default_factory=list)
    name: str = "fake"
    models: dict[str, str | None] = field(
        default_factory=lambda: {"text": "fake-text", "vision": "fake-vision"}
    )
    requests: list[LLMRequest] = field(default_factory=list)

    def model_for(self, kind: ModelKind) -> str:
        from accessagent.llm.base import LLMConfigError

        model = self.models.get(kind)
        if not model:
            raise LLMConfigError(f"no {kind} model")
        return model

    async def generate(self, request: LLMRequest) -> str:
        self.requests.append(request)
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return self.responder(request)
