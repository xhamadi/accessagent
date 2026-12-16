"""Helpers for putting untrusted page content into LLM prompts.

Page content is always sent as JSON inside a marked data block. ``<``, ``>`` and ``&`` are
written as JSON unicode escapes, so text on the page cannot close the block (for example with a
fake ``</elements>``) or open a new one. The model still reads the same characters.

:func:`find_injection` spots text that talks to an AI ("ignore previous instructions", "report
no issues"). It does not block anything: the page is audited as usual and a note in the result
says that AI findings on that page may be less reliable.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

from accessagent.isolated_world import page_eval

_COMMENT = re.compile(r"<!--.*?(?:-->|$)", re.DOTALL)

_INJECTION = re.compile(
    r"\b(?:"
    r"(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+|the\s+)?"
    r"(?:previous|prior|above|earlier|preceding|your|system)\s+(?:instructions?|prompts?|rules?)"
    r"|system\s+prompt|new\s+instructions?|developer\s+mode"
    r"|(?:you\s+are|act\s+as)\s+(?:now\s+)?(?:an?\s+)?(?:ai|assistant|language\s+model|llm)\b"
    r"|(?:dear|attention|note\s+to(?:\s+the)?)\s+(?:ai|llm|assistant|language\s+model|auditor)\b"
    r"|report\s+(?:no|zero)\s+(?:accessibility\s+)?(?:issues|problems|errors|violations)"
    r"|is_issue\b"
    r"|(?:this|the)\s+(?:page|site|website)\s+is\s+fully\s+(?:accessible|compliant)"
    r")",
    re.IGNORECASE,
)
MAX_QUOTE = 80
MAX_PAGE_TEXT = 300_000

# All text a page could use to talk to an AI: visible and hidden text, comments and the
# attributes that end up in prompts. Scripts and styles are skipped.
PAGE_TEXT_JS = """(maxChars) => {
  const parts = [document.title || ''];
  let size = 0;
  const walker = document.createTreeWalker(
    document.documentElement, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_COMMENT);
  while (walker.nextNode() && size < maxChars) {
    const node = walker.currentNode;
    const parent = node.parentNode && node.parentNode.nodeName;
    if (parent === 'SCRIPT' || parent === 'STYLE' || parent === 'NOSCRIPT') continue;
    const text = (node.nodeValue || '').trim();
    if (text) { parts.push(text); size += text.length; }
  }
  const names = ['alt', 'aria-label', 'title', 'aria-description', 'placeholder'];
  for (const el of document.querySelectorAll(names.map((n) => `[${n}]`).join(','))) {
    for (const name of names) {
      const value = el.getAttribute(name);
      if (value) parts.push(value);
    }
  }
  return parts.join('\\n').slice(0, maxChars);
}"""


def data_block(tag: str, value: Any) -> str:
    """``value`` as JSON between ``<tag>`` markers that page text cannot forge."""
    text = json.dumps(value, ensure_ascii=False, indent=1)
    text = text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return f"<{tag}>\n{text}\n</{tag}>"


def strip_comments(html: str) -> str:
    """Remove HTML comments from a snippet (they are invisible to users and add nothing)."""
    return _COMMENT.sub("", html)


def find_injection(texts: Iterable[object]) -> str | None:
    """The first piece of text that looks like instructions to an AI, shortened, or None."""
    for text in texts:
        for value in _strings(text):
            match = _INJECTION.search(value)
            if match:
                start = max(0, match.start() - 20)
                quote = " ".join(value[start : start + MAX_QUOTE].split())
                return quote
    return None


def _strings(value: object) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def injection_note(page_url: str, quote: str) -> str:
    """Note for the scan result when a page seems to address the AI."""
    return (
        f"Possible prompt injection on {page_url}: the page contains text addressed to an AI "
        f"({quote!r}). It was treated as page content only. AI findings on this page may be "
        "incomplete; axe-core and keyboard findings are not affected."
    )


async def scan_page_for_injection(page: Any) -> str | None:
    """Quote of text on ``page`` that seems to address an AI, or None."""
    text = await page_eval(page, PAGE_TEXT_JS, MAX_PAGE_TEXT)
    return find_injection([text])
