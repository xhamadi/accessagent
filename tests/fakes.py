"""Fake LLM providers for tests (no network, deterministic)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from accessagent.llm.base import LLMRequest, ModelKind

_ELEMENTS = re.compile(r"<elements>\s*(.*?)\s*</elements>", re.DOTALL)
FILE_NAME = re.compile(r"\.(jpe?g|png|gif|svg)$", re.IGNORECASE)


def elements_in(prompt: str) -> list[dict]:
    """The element list the vision auditor put in a prompt."""
    match = _ELEMENTS.search(prompt)
    return json.loads(match.group(1)) if match else []


def rule_based_verdicts(request: LLMRequest) -> str:
    """Answers like a sensible vision model would for the fixture site's seeded bugs."""
    verdicts = []
    for element in elements_in(request.prompt):
        issue: tuple[str, str] | None = None
        kind = element["kind"]
        if kind == "image" and FILE_NAME.search(element.get("alt") or ""):
            issue = ("1.1.1", "Alt text is a file name.")
        elif kind == "link" and element.get("name", "").strip().lower() == "click here":
            issue = ("2.4.4", "Link text 'click here' does not describe the target.")
        elif kind == "text_over_image":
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
