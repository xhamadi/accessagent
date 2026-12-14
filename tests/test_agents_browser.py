"""Vision auditor (with a fake LLM) and keyboard agent on the fixture site, in a real browser."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from playwright.async_api import BrowserContext, async_playwright

from accessagent.agents.imaging import ImageShrinker
from accessagent.agents.keyboard_agent import KeyboardAgent
from accessagent.agents.vision_auditor import VisionAuditor
from accessagent.browser import launch_browser, new_context
from accessagent.config import Settings
from accessagent.llm.base import LLMConfigError
from accessagent.llm.client import LLMClient
from accessagent.models import Issue
from accessagent.scanner import run_scan
from conftest import SiteServer, make_test_settings
from fakes import FakeProvider, elements_in

pytestmark = pytest.mark.browser


@pytest.fixture
async def context(test_settings: Settings) -> AsyncIterator[BrowserContext]:
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, test_settings)
        try:
            yield await new_context(browser, test_settings)
        finally:
            await browser.close()


def rules(issues: list[Issue]) -> set[str]:
    return {issue.rule_id for issue in issues}


# --- keyboard agent --------------------------------------------------------------------------


async def keyboard_audit(context: BrowserContext, url: str):
    page = await context.new_page()
    await page.goto(url)
    return await KeyboardAgent(max_presses=100).audit(page, url)


async def test_keyboard_finds_invisible_focus_and_unreachable_button(
    context: BrowserContext, site_server: SiteServer
) -> None:
    result = await keyboard_audit(context, site_server.url("/keyboard.html"))
    assert result.complete
    by_rule = {i.rule_id: i for i in result.issues}
    assert set(by_rule) == {"keyboard-focus-not-visible", "keyboard-unreachable"}
    assert "Back to the shop" in by_rule["keyboard-focus-not-visible"].description
    assert "Save draft" in by_rule["keyboard-unreachable"].description
    assert by_rule["keyboard-unreachable"].wcag_criteria == ["2.1.1"]
    assert all(i.source == "keyboard" for i in result.issues)
    assert len(result.focus_order) == 3  # two links + Cancel


async def test_keyboard_detects_trap(context: BrowserContext, site_server: SiteServer) -> None:
    result = await keyboard_audit(context, site_server.url("/trap.html"))
    assert not result.complete
    trap = [i for i in result.issues if i.rule_id == "keyboard-trap"]
    assert len(trap) == 1
    assert trap[0].severity == "critical"
    assert trap[0].wcag_criteria == ["2.1.2"]
    # the link after the trap is not reported as unreachable: the trap is the real problem
    assert "keyboard-unreachable" not in rules(result.issues)


async def test_keyboard_reports_missing_skip_link(
    context: BrowserContext, site_server: SiteServer
) -> None:
    result = await keyboard_audit(context, site_server.url("/"))
    assert "keyboard-skip-link" in rules(result.issues)


async def test_keyboard_clean_page_has_no_issues(
    context: BrowserContext, site_server: SiteServer
) -> None:
    result = await keyboard_audit(context, site_server.url("/about.html"))
    assert result.complete
    assert result.issues == []


# --- vision auditor --------------------------------------------------------------------------


async def vision_audit(
    context: BrowserContext,
    url: str,
    provider: FakeProvider,
    tmp_path: Path,
    axe_selectors: list[str] | None = None,
    **settings_update,
):
    settings = make_test_settings().model_copy(update=settings_update)
    client = LLMClient(provider, max_calls=settings.llm_max_calls_per_scan)
    shrinker = ImageShrinker(context)
    auditor = VisionAuditor(
        client, settings, shrinker, evidence_dir=tmp_path / "vision", evidence_base=tmp_path
    )
    page = await context.new_page()
    await page.goto(url)
    try:
        return await auditor.audit(page, url, axe_selectors=axe_selectors or [], page_index=1)
    finally:
        await shrinker.close()


async def test_vision_finds_seeded_semantic_bugs(
    context: BrowserContext, site_server: SiteServer, tmp_path: Path
) -> None:
    provider = FakeProvider()
    result = await vision_audit(context, site_server.url("/gallery.html"), provider, tmp_path)
    assert rules(result.issues) == {
        "vision-alt-text",
        "vision-link-purpose",
        "vision-text-contrast",
    }
    assert all(i.source == "vision" and i.confidence == 0.9 for i in result.issues)
    alt = next(i for i in result.issues if i.rule_id == "vision-alt-text")
    assert "image123.jpg" in alt.html_snippet
    # every issue has a small JPEG crop as evidence
    for issue in result.issues:
        assert issue.evidence_path is not None
        crop = (tmp_path / issue.evidence_path).read_bytes()
        assert crop[:2] == b"\xff\xd8"
        assert len(crop) < 40_000


async def test_vision_batches_and_shrinks_images(
    context: BrowserContext, site_server: SiteServer, tmp_path: Path
) -> None:
    provider = FakeProvider()
    await vision_audit(
        context,
        site_server.url("/gallery.html"),
        provider,
        tmp_path,
        vision_batch_size=2,
        vision_image_max_px=64,
    )
    assert len(provider.requests) >= 2
    for request in provider.requests:
        assert request.kind == "vision"
        assert len(request.images) == len(elements_in(request.prompt)) <= 2
        for image in request.images:
            assert image.mime_type == "image/jpeg"
            assert len(image.data) < 8_000  # 64 px JPEG


async def test_vision_skips_elements_axe_already_flagged(
    context: BrowserContext, site_server: SiteServer, tmp_path: Path
) -> None:
    provider = FakeProvider()
    result = await vision_audit(
        context,
        site_server.url("/gallery.html"),
        provider,
        tmp_path,
        axe_selectors=["main > p > a"],
    )
    sent = [e for r in provider.requests for e in elements_in(r.prompt)]
    assert not any(e.get("name") == "click here" for e in sent)
    assert "vision-link-purpose" not in rules(result.issues)


async def test_vision_stops_when_call_budget_is_used_up(
    context: BrowserContext, site_server: SiteServer, tmp_path: Path
) -> None:
    provider = FakeProvider()
    result = await vision_audit(
        context,
        site_server.url("/gallery.html"),
        provider,
        tmp_path,
        vision_batch_size=1,
        llm_max_calls_per_scan=2,
    )
    assert result.reviewed == 2
    assert any("call limit" in note for note in result.notes)


# --- whole scan with all agents ---------------------------------------------------------------


async def test_scan_with_all_agents(site_server: SiteServer) -> None:
    settings = make_test_settings().model_copy(
        update={"llm_enabled": True, "max_pages_per_scan": 3}
    )
    result = await run_scan(site_server.url("/gallery.html"), settings, llm_provider=FakeProvider())
    assert result.agents == ["axe", "vision", "keyboard"]
    assert result.llm is not None
    assert result.llm.provider == "fake"
    assert result.llm.calls >= 1
    sources = {i.source for i in result.issues}
    assert {"axe", "vision"} <= sources
    gallery = result.pages[0]
    assert gallery.vision_elements_reviewed > 0
    assert gallery.keyboard_traversal_complete is True


async def test_scan_continues_when_llm_is_misconfigured(site_server: SiteServer) -> None:
    settings = make_test_settings().model_copy(
        update={"llm_enabled": True, "max_pages_per_scan": 1}
    )
    broken = FakeProvider(models={"text": None, "vision": None})
    result = await run_scan(site_server.url("/keyboard.html"), settings, llm_provider=broken)
    assert result.agents == ["axe", "keyboard"]
    assert result.llm is not None
    assert result.llm.disabled_reason
    assert "keyboard-unreachable" in rules(result.issues)


async def test_scan_disables_vision_after_config_error_mid_scan(site_server: SiteServer) -> None:
    settings = make_test_settings().model_copy(
        update={"llm_enabled": True, "max_pages_per_scan": 2}
    )
    provider = FakeProvider(answers=[LLMConfigError("API key rejected")])
    result = await run_scan(site_server.url("/gallery.html"), settings, llm_provider=provider)
    assert result.llm is not None
    assert result.llm.disabled_reason == "API key rejected"
    assert len(provider.requests) == 1  # not retried on the next page
    assert any("vision: disabled" in e for e in result.pages[0].agent_errors)


async def test_keyboard_starts_at_top_even_if_page_moved_focus(
    context: BrowserContext, site_server: SiteServer
) -> None:
    """Regression: a page that focuses its heading on load made the agent skip the header."""
    result = await keyboard_audit(context, site_server.url("/autofocus.html"))
    assert result.complete
    assert result.issues == []
    assert len(result.focus_order) == 4


async def test_keyboard_positive_tabindex_is_reachable(
    context: BrowserContext, site_server: SiteServer
) -> None:
    """Regression: starting from the top skipped elements with tabindex > 0 (they come first)."""
    result = await keyboard_audit(context, site_server.url("/tabindex.html"))
    rules = sorted(i.rule_id for i in result.issues)
    assert "keyboard-unreachable" not in rules
    assert "keyboard-positive-tabindex" in rules
    assert len(result.focus_order) == 3
