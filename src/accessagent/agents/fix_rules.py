"""Deterministic fixes that need no LLM.

Each rule gets the issue plus facts about the element collected in the browser
(``fix_context.js``) and returns DOM patch operations and an explanation, or ``None`` when the
problem needs a model (for example: what an image shows) or a human.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape
from typing import Any

from accessagent.agents.contrast import (
    adjust_foreground,
    contrast_ratio,
    parse_css_color,
    required_ratio,
    to_hex,
)
from accessagent.models import Issue, PatchOp

FOCUS_CSS = "outline: 3px solid #1a5fb4 !important; outline-offset: 2px !important;"
SKIP_LINK_CSS = (
    ".accessagent-skip-link { position: absolute; left: -10000px; top: 0; }\n"
    ".accessagent-skip-link:focus { left: 0.5rem; top: 0.5rem; z-index: 10000;"
    " padding: 0.5rem 1rem; background: #ffffff; color: #1a1a1a; outline: 3px solid #1a5fb4; }"
)


@dataclass
class RuleFix:
    ops: list[PatchOp]
    explanation: str
    advice_code: str | None = None
    """Shown instead of a patch when the fix needs a script change (status unverifiable)."""
    notes: list[str] = field(default_factory=list)


Element = dict[str, Any]
PageFacts = dict[str, Any]
Rule = Callable[[Issue, Element, PageFacts], RuleFix | None]

# --- language guess for a missing lang attribute ----------------------------------------------

_STOPWORDS = {
    "en": {"the", "and", "of", "to", "is", "in", "for", "with", "you", "our"},
    "cs": {"a", "je", "na", "se", "v", "pro", "že", "jsou", "nebo", "také"},
    "sk": {"a", "je", "na", "sa", "v", "pre", "že", "sú", "alebo", "tiež"},
    "de": {"und", "der", "die", "das", "ist", "nicht", "mit", "für", "sie", "ein"},
    "fr": {"et", "le", "la", "les", "est", "pour", "avec", "des", "une", "dans"},
    "es": {"y", "el", "la", "los", "es", "para", "con", "una", "por", "que"},
}


def guess_language(text: str) -> str:
    """Best-effort ISO 639-1 code from common words (defaults to English)."""
    words = re.findall(r"[^\W\d_]+", text.lower())
    if not words:
        return "en"
    scores = {lang: sum(w in stop for w in words) for lang, stop in _STOPWORDS.items()}
    best = max(scores, key=lambda lang: scores[lang])
    return best if scores[best] >= 2 else "en"


# --- helpers ----------------------------------------------------------------------------------


def _css_rule(selector: str, declarations: str) -> PatchOp:
    return PatchOp(op="add_css", css=f"{selector} {{ {declarations} }}")


def _humanize(name: str) -> str:
    text = re.sub(r"[_\-\[\]]+", " ", name)
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text).strip()
    return text[:1].upper() + text[1:]


# --- rules ------------------------------------------------------------------------------------


def fix_color_contrast(issue: Issue, el: Element, _page: PageFacts) -> RuleFix | None:
    fg = parse_css_color(el.get("color"))
    bg = parse_css_color(el.get("background"))
    if fg is None or bg is None or el.get("background_image"):
        return None
    target = required_ratio(el.get("font_size", 16), el.get("font_weight", 400))
    new_fg = adjust_foreground(fg, bg, target)
    return RuleFix(
        ops=[_css_rule(issue.selector, f"color: {to_hex(new_fg)} !important;")],
        explanation=(
            f"Text colour {to_hex(fg)} on {to_hex(bg)} has contrast "
            f"{contrast_ratio(fg, bg):.2f}:1; {to_hex(new_fg)} reaches "
            f"{contrast_ratio(new_fg, bg):.2f}:1 (needs {target}:1) with the smallest change."
        ),
    )


def fix_text_over_image(issue: Issue, _el: Element, _page: PageFacts) -> RuleFix | None:
    return RuleFix(
        ops=[
            _css_rule(
                issue.selector,
                "background-color: rgba(0, 0, 0, 0.75); color: #ffffff !important; "
                "padding: 0.25em 0.5em;",
            )
        ],
        explanation=(
            "Put a dark, mostly opaque backdrop behind the text so it stays readable on every "
            "part of the image (white on the backdrop is above 7:1)."
        ),
    )


def fix_target_size(issue: Issue, _el: Element, _page: PageFacts) -> RuleFix | None:
    return RuleFix(
        ops=[
            _css_rule(issue.selector, "display: inline-block; min-width: 24px; min-height: 24px;")
        ],
        explanation="Make the target at least 24 by 24 CSS pixels (WCAG 2.5.8).",
    )


def fix_html_lang(_issue: Issue, _el: Element, page: PageFacts) -> RuleFix | None:
    lang = guess_language(page.get("text_sample", ""))
    return RuleFix(
        ops=[PatchOp(op="set_attributes", selector="html", attributes={"lang": lang})],
        explanation=(
            f'Declare the page language so screen readers pronounce it correctly; "{lang}" was '
            "guessed from the page text - check it."
        ),
    )


def fix_document_title(_issue: Issue, _el: Element, page: PageFacts) -> RuleFix | None:
    title = page.get("h1") or ""
    if not title:
        return None
    if page.get("has_title_element"):
        op = PatchOp(op="set_text", selector="head > title", text=title)
    else:
        op = PatchOp(
            op="insert_html",
            selector="head",
            position="afterbegin",
            html=f"<title>{escape(title)}</title>",
        )
    return RuleFix(ops=[op], explanation="Give the page a descriptive title (taken from its h1).")


def fix_missing_label(issue: Issue, el: Element, _page: PageFacts) -> RuleFix | None:
    attrs = el.get("attrs", {})
    text = attrs.get("placeholder") or attrs.get("title")
    if not text and attrs.get("name"):
        text = _humanize(attrs["name"])
    if not text:
        return None
    if attrs.get("id") and el.get("tag") in {"input", "select", "textarea"}:
        label = f'<label for="{escape(attrs["id"])}">{escape(text)}</label> '
        return RuleFix(
            ops=[PatchOp(op="insert_html", selector=issue.selector, html=label)],
            explanation="Add a visible label connected to the field with for/id.",
        )
    return RuleFix(
        ops=[
            PatchOp(op="set_attributes", selector=issue.selector, attributes={"aria-label": text})
        ],
        explanation="Give the field an accessible name (a visible <label> is even better).",
    )


def fix_name_from_title(issue: Issue, el: Element, _page: PageFacts) -> RuleFix | None:
    title = el.get("attrs", {}).get("title")
    if not title:
        return None
    return RuleFix(
        ops=[
            PatchOp(op="set_attributes", selector=issue.selector, attributes={"aria-label": title})
        ],
        explanation="Use the element's title as its accessible name.",
    )


def fix_focus_visible(issue: Issue, _el: Element, _page: PageFacts) -> RuleFix | None:
    sel = issue.selector
    return RuleFix(
        ops=[PatchOp(op="add_css", css=f"{sel}:focus, {sel}:focus-visible {{ {FOCUS_CSS} }}")],
        explanation="Restore a clearly visible focus outline instead of outline: none.",
    )


def fix_focus_offscreen(issue: Issue, _el: Element, _page: PageFacts) -> RuleFix | None:
    sel = issue.selector
    css = (
        f"{sel}:focus, {sel}:focus-visible {{ position: fixed !important; top: 0.5rem !important;"
        " left: 0.5rem !important; right: auto !important; bottom: auto !important;"
        " transform: none !important; clip: auto !important; clip-path: none !important;"
        " width: auto !important; height: auto !important; overflow: visible !important;"
        " z-index: 2147483647 !important; background: #ffffff !important;"
        f" color: #1b1f24 !important; padding: 0.5rem 1rem !important; {FOCUS_CSS} }}"
    )
    return RuleFix(
        ops=[PatchOp(op="add_css", css=css)],
        explanation=(
            "Show the element on screen while it has keyboard focus (a common pattern for skip "
            "links), with a visible outline."
        ),
    )


def fix_unreachable(issue: Issue, el: Element, _page: PageFacts) -> RuleFix | None:
    tabindex = el.get("attrs", {}).get("tabindex")
    if tabindex is not None and tabindex.strip().startswith("-"):
        return RuleFix(
            ops=[
                PatchOp(op="set_attributes", selector=issue.selector, attributes={"tabindex": None})
            ],
            explanation='Remove tabindex="-1" so the control is in the Tab order again.',
        )
    if not el.get("natively_focusable"):
        return RuleFix(
            ops=[
                PatchOp(op="set_attributes", selector=issue.selector, attributes={"tabindex": "0"})
            ],
            explanation=(
                'Add tabindex="0" so the control can be focused. It also needs Enter/Space key '
                "handlers; a native <button> or <a href> would be better."
            ),
        )
    return None


def fix_positive_tabindex(issue: Issue, _el: Element, _page: PageFacts) -> RuleFix | None:
    return RuleFix(
        ops=[PatchOp(op="set_attributes", selector=issue.selector, attributes={"tabindex": "0"})],
        explanation="Use tabindex=0 and order the HTML so the natural focus order is logical.",
    )


def fix_skip_link(issue: Issue, el: Element, _page: PageFacts) -> RuleFix | None:
    attrs = el.get("attrs", {})
    target_id = attrs.get("id") or "main-content"
    ops: list[PatchOp] = []
    if not attrs.get("id"):
        ops.append(
            PatchOp(op="set_attributes", selector=issue.selector, attributes={"id": target_id})
        )
    ops.append(
        PatchOp(
            op="insert_html",
            selector="body",
            position="afterbegin",
            html=(
                f'<a class="accessagent-skip-link" href="#{escape(target_id)}">'
                "Skip to main content</a>"
            ),
        )
    )
    ops.append(PatchOp(op="add_css", css=SKIP_LINK_CSS))
    return RuleFix(
        ops=ops,
        explanation="Add a 'Skip to main content' link as the first focusable element.",
    )


def fix_keyboard_trap(_issue: Issue, _el: Element, _page: PageFacts) -> RuleFix | None:
    return RuleFix(
        ops=[],
        explanation=(
            "A script cancels the Tab key inside this group. Let Tab move on (only trap focus in "
            "modal dialogs, and close them with Escape). This is a script change, so it cannot "
            "be applied and verified in the page DOM."
        ),
        advice_code=(
            "element.addEventListener('keydown', (event) => {\n"
            "  if (event.key === 'Tab') {\n"
            "    // Do not call event.preventDefault() here: let the browser move focus.\n"
            "  }\n"
            "});"
        ),
    )


def fix_focus_changes_context(_issue: Issue, _el: Element, _page: PageFacts) -> RuleFix | None:
    return RuleFix(
        ops=[],
        explanation=(
            "A focus handler navigates away. Only change context on an explicit action "
            "(click, Enter, a submit button)."
        ),
        advice_code="// Move the navigation from the 'focus' handler to a 'click' handler.",
    )


RULES: dict[str, Rule] = {
    "color-contrast": fix_color_contrast,
    "color-contrast-enhanced": fix_color_contrast,
    "vision-text-contrast": fix_text_over_image,
    "target-size": fix_target_size,
    "html-has-lang": fix_html_lang,
    "html-lang-valid": fix_html_lang,
    "document-title": fix_document_title,
    "label": fix_missing_label,
    "select-name": fix_missing_label,
    "vision-form-label": fix_missing_label,
    "button-name": fix_name_from_title,
    "link-name": fix_name_from_title,
    "keyboard-focus-not-visible": fix_focus_visible,
    "keyboard-focus-offscreen": fix_focus_offscreen,
    "keyboard-unreachable": fix_unreachable,
    "keyboard-positive-tabindex": fix_positive_tabindex,
    "tabindex": fix_positive_tabindex,
    "keyboard-skip-link": fix_skip_link,
    "keyboard-trap": fix_keyboard_trap,
    "keyboard-focus-changes-context": fix_focus_changes_context,
}

PAGE_LEVEL_RULES = {"html-has-lang", "html-lang-valid", "document-title"}


def rule_fix(issue: Issue, element: Element, page: PageFacts) -> RuleFix | None:
    """Deterministic fix for ``issue``, or None if it needs the LLM."""
    rule = RULES.get(issue.rule_id)
    if rule is None:
        return None
    if not element.get("found") and issue.rule_id not in PAGE_LEVEL_RULES:
        return None
    return rule(issue, element, page)
