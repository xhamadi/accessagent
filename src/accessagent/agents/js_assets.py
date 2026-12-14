"""Loads the browser-side scripts in ``agents/js`` and wraps them as Playwright functions."""

from __future__ import annotations

from functools import cache
from importlib.resources import files


@cache
def _read(name: str) -> str:
    return (files("accessagent.agents") / "js" / name).read_text(encoding="utf-8")


def page_function(name: str, *, arg: str | None = None, is_async: bool = False) -> str:
    """Return ``(arg) => { <common helpers> <script body> }`` for ``page.evaluate``."""
    params = arg or ""
    prefix = "async " if is_async else ""
    return f"{prefix}({params}) => {{\n{_read('common.js')}\n{_read(name)}\n}}"
