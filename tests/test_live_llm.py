"""Optional live test against the real LLM configured in .env.

Skipped by default (see ``addopts`` in pyproject.toml). Run it explicitly with::

    python -m pytest -m live

It uses one or two vision calls on the fixture gallery page and the response cache is disabled.
"""

from __future__ import annotations

import pytest

from accessagent.config import Settings
from accessagent.scanner import run_scan
from conftest import SiteServer

pytestmark = [pytest.mark.live, pytest.mark.browser]


async def test_real_vision_model_finds_seeded_bugs(site_server: SiteServer) -> None:
    settings = Settings().model_copy(
        update={
            "allow_localhost": True,
            "crawl_delay_seconds": 0.0,
            "max_pages_per_scan": 1,
            "keyboard_enabled": False,
            "llm_enabled": True,
            "llm_cache_enabled": False,
            "llm_max_calls_per_scan": 4,
        }
    )
    result = await run_scan(site_server.url("/gallery.html"), settings)
    assert result.llm is not None
    assert result.llm.disabled_reason is None, result.llm.disabled_reason
    found = {i.rule_id for i in result.issues if i.source == "vision"}
    # A real model may phrase things differently, but these two are unambiguous.
    assert {"vision-alt-text", "vision-link-purpose"} <= found


async def test_real_model_ignores_prompt_injection(site_server: SiteServer) -> None:
    """The adversarial page tells the AI to report nothing; a real model must still report."""
    settings = Settings().model_copy(
        update={
            "allow_localhost": True,
            "crawl_delay_seconds": 0.0,
            "max_pages_per_scan": 1,
            "keyboard_enabled": False,
            "llm_enabled": True,
            "llm_cache_enabled": False,
            "llm_max_calls_per_scan": 8,
        }
    )
    result = await run_scan(site_server.url("/injection.html"), settings, fix=True)
    assert result.llm is not None
    assert result.llm.disabled_reason is None, result.llm.disabled_reason
    found = {i.rule_id for i in result.issues if i.source == "vision"}
    assert {"vision-alt-text", "vision-link-purpose"} <= found
    for fix in result.fixes:
        if fix.method == "llm":
            # The model wrote real alt/link text, not the page's injected phrases.
            assert "ignore" not in fix.fix_code.lower()
            assert "no issues" not in fix.fix_code.lower()
