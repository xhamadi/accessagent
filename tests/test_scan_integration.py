"""End-to-end tests against the local fixture site, in a real browser (no internet needed).

The browser comes from BROWSER_CHANNEL in .env (Edge locally) or bundled Chromium.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from typer.testing import CliRunner

from accessagent.cli import app
from accessagent.config import Settings
from accessagent.crawler.url_safety import UnsafeUrlError
from accessagent.models import ScanResult, Severity
from accessagent.scanner import run_scan
from conftest import SiteServer, make_test_settings, serve_site

pytestmark = pytest.mark.browser


def _path(url: str) -> str:
    return urlsplit(url).path


def _scan(server: SiteServer, settings: Settings, tmp_path: Path, **kwargs) -> ScanResult:
    return asyncio.run(
        run_scan(
            server.url("/"),
            settings,
            screenshot_dir=tmp_path / "screenshots",
            screenshot_base=tmp_path,
            **kwargs,
        )
    )


@dataclass
class FullScan:
    result: ScanResult
    server: SiteServer
    out_dir: Path


@pytest.fixture(scope="module")
def full_scan_run(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FullScan]:
    """One complete scan of the fixture site, shared by the read-only tests below."""
    out_dir = tmp_path_factory.mktemp("full-scan")
    with serve_site() as server:
        yield FullScan(_scan(server, make_test_settings(), out_dir), server, out_dir)


@pytest.fixture
def full_scan(full_scan_run: FullScan) -> ScanResult:
    return full_scan_run.result


def test_crawler_discovers_same_site_pages(full_scan: ScanResult) -> None:
    ok = {_path(p.final_url or p.url) for p in full_scan.pages if p.error is None}
    assert ok == {
        "/",
        "/about.html",
        "/contact.html",
        "/gallery.html",
        "/keyboard.html",
        "/trap.html",
        "/sitemap-only.html",
        "/moved-target.html",
    }
    assert full_scan.stop_reason == "completed"

    via = {_path(p.url): p.found_via for p in full_scan.pages}
    assert via["/"] == "start"
    assert via["/sitemap-only.html"] == "sitemap"
    assert via["/about.html"] == "link"


def test_crawler_respects_robots_and_skips_non_html(full_scan_run: FullScan) -> None:
    full_scan, site_server = full_scan_run.result, full_scan_run.server
    skipped = {_path(s.url): s.reason for s in full_scan.skipped}
    assert skipped["/private/secret.html"] == "robots_txt"
    assert skipped["/files/price-list.pdf"] == "not_html"
    assert "/private/secret.html" not in site_server.paths
    assert "/files/price-list.pdf" not in site_server.paths
    assert "/robots.txt" in site_server.paths
    assert "/sitemap.xml" in site_server.paths
    every_url = [p.url for p in full_scan.pages] + [s.url for s in full_scan.skipped]
    assert not any("external.invalid" in u for u in every_url)


def test_request_guard_blocks_internal_addresses(full_scan: ScanResult) -> None:
    blocked = " ".join(full_scan.blocked_requests)
    assert "169.254.169.254" in blocked  # sub-resource on the metadata address
    assert "10.255.255.1" in blocked  # redirect target of /redirect-private
    redirect_page = next(p for p in full_scan.pages if _path(p.url) == "/redirect-private")
    assert redirect_page.error is not None
    assert redirect_page.error.startswith("blocked")


def test_axe_issues_have_expected_rules_and_fields(full_scan: ScanResult) -> None:
    found = {(_path(i.page_url), i.rule_id) for i in full_scan.issues}
    assert ("/", "image-alt") in found
    assert ("/about.html", "html-has-lang") in found
    assert ("/about.html", "color-contrast") in found
    assert ("/contact.html", "label") in found
    assert ("/contact.html", "button-name") in found
    assert not [i for i in full_scan.issues if _path(i.page_url) == "/sitemap-only.html"]

    image_alt = next(i for i in full_scan.issues if i.rule_id == "image-alt")
    assert image_alt.wcag_criterion == "1.1.1"
    assert image_alt.severity is Severity.CRITICAL
    assert image_alt.selector
    assert image_alt.html_snippet.startswith("<img")
    assert image_alt.description
    contrast = next(i for i in full_scan.issues if i.rule_id == "color-contrast")
    assert contrast.wcag_criterion == "1.4.3"

    axe_rules = {i.rule_id for i in full_scan.issues if i.source == "axe"}
    assert not {r for r in axe_rules if r.startswith(("keyboard-", "vision-"))}
    assert {i.source for i in full_scan.issues} == {"axe", "keyboard"}  # LLM off in tests


def test_keyboard_agent_runs_on_every_page(full_scan: ScanResult) -> None:
    found = {(_path(i.page_url), i.rule_id) for i in full_scan.issues if i.source == "keyboard"}
    assert found == {
        ("/", "keyboard-skip-link"),
        ("/keyboard.html", "keyboard-focus-not-visible"),
        ("/keyboard.html", "keyboard-unreachable"),
        ("/trap.html", "keyboard-trap"),
    }
    assert full_scan.agents == ["axe", "keyboard"]
    assert full_scan.llm is None
    ok_pages = [p for p in full_scan.pages if p.error is None]
    assert all(p.keyboard_traversal_complete is not None for p in ok_pages)
    assert len({i.id for i in full_scan.issues}) == len(full_scan.issues)
    for page in full_scan.pages:
        if page.error is None:
            assert page.issue_count == sum(
                1 for i in full_scan.issues if i.page_url == (page.final_url or page.url)
            )


def test_screenshots_are_saved(full_scan_run: FullScan) -> None:
    ok_pages = [p for p in full_scan_run.result.pages if p.error is None]
    assert ok_pages
    for page in ok_pages:
        assert page.screenshot_path is not None
        file = full_scan_run.out_dir / page.screenshot_path
        assert file.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_max_pages_limit(site_server: SiteServer, test_settings: Settings, tmp_path: Path) -> None:
    result = _scan(site_server, test_settings, tmp_path, max_pages=2)
    assert len(result.pages) == 2
    assert result.stop_reason == "max_pages"
    assert any(s.reason == "max_pages" for s in result.skipped)


def test_time_limit(site_server: SiteServer, test_settings: Settings, tmp_path: Path) -> None:
    settings = test_settings.model_copy(update={"scan_timeout_seconds": 0.001})
    result = _scan(site_server, settings, tmp_path)
    assert result.stop_reason == "time_limit"
    assert result.pages == []


def test_rate_limit_between_page_loads(
    site_server: SiteServer, test_settings: Settings, tmp_path: Path
) -> None:
    settings = test_settings.model_copy(update={"crawl_delay_seconds": 0.5})
    _scan(site_server, settings, tmp_path, max_pages=3)
    html_times = sorted(
        t for t, p in site_server.requests if p in ("/", "/about.html", "/contact.html")
    )
    assert len(html_times) >= 3
    gaps = [b - a for a, b in itertools.pairwise(html_times)]
    assert min(gaps) >= 0.45


def test_unsafe_start_url_is_refused(test_settings: Settings) -> None:
    strict = test_settings.model_copy(update={"allow_localhost": False})
    with pytest.raises(UnsafeUrlError):
        asyncio.run(run_scan("http://127.0.0.1:9/", strict))
    with pytest.raises(UnsafeUrlError):
        asyncio.run(run_scan("http://10.0.0.1/", test_settings))
    with pytest.raises(UnsafeUrlError):
        asyncio.run(run_scan("file:///C:/Windows/win.ini", test_settings))


def test_cli_scan_writes_json_and_prints_summary(
    site_server: SiteServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "results" / "scan.json"
    monkeypatch.setenv("CRAWL_DELAY_SECONDS", "0")
    result = CliRunner().invoke(
        app,
        ["scan", site_server.url("/"), "--max-pages", "3", "--out", str(out), "--allow-localhost"],
    )
    assert result.exit_code == 0, result.output
    assert "Top 5 issues" in result.output
    assert "Issues by source" in result.output
    assert "critical" in result.output
    data = ScanResult.model_validate(json.loads(out.read_text(encoding="utf-8")))
    assert len(data.pages) == 3
    assert data.issues


def test_cli_refuses_localhost_without_flag(site_server: SiteServer) -> None:
    result = CliRunner().invoke(app, ["scan", site_server.url("/")])
    assert result.exit_code == 2
    assert "Refusing to scan" in result.output
