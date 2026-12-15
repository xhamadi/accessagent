"""XSS: hostile content from a scanned page stays inert in the report, JSON, history and web UI.

The fixture page puts script tags and event handlers into its title, headings, alt text, link
text, attributes and URL. After a real scan through the web API, every place that shows scan
results is checked, in a real browser where it renders HTML.
"""

from __future__ import annotations

import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest
import uvicorn
from playwright.async_api import Page, async_playwright

from accessagent.api.app import create_app
from accessagent.api.manager import default_runner
from accessagent.browser import launch_browser
from accessagent.config import Settings
from conftest import SiteServer, make_test_settings

pytestmark = pytest.mark.browser

# Function names used by the payloads. If any of them ever ran, the page would throw
# ReferenceError; if markup were injected, these elements would exist in the DOM.
RAW_PAYLOADS = [
    re.compile(r"<script>\s*xss", re.I),
    re.compile(r"<img[^>]*onerror\s*=\s*xss", re.I),
    re.compile(r"<svg[^>]*onload", re.I),
    re.compile(r"<b[^>]*onmouseover", re.I),
    re.compile(r"""<a\s[^>]*href\s*=\s*["']?\s*javascript:""", re.I),
]
INJECTED_DOM = (
    "script:not([src]), img[src='x'], svg[onload], [onerror], [onload], [onmouseover], "
    "a[href^='javascript:']"
)


def assert_no_raw_payload(text: str, where: str) -> None:
    for pattern in RAW_PAYLOADS:
        assert not pattern.search(text), f"unescaped payload {pattern.pattern!r} in {where}"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


UI_PAYLOAD = "<img src=x onerror=xssUi()><script>xssUi()</script>"


async def hostile_runner(url, settings, scan_id, scan_dir, on_event, fix):
    """A real scan, then hostile text in every field the web UI shows.

    A real page cannot reach some of these fields (URLs arrive percent-encoded, axe writes
    its own descriptions), but the LLM can write explanations, so the UI must treat all of
    them as text.
    """
    on_event({"type": "page_done", "url": UI_PAYLOAD, "index": 1, "issues": 1})
    result = await default_runner(url, settings, scan_id, scan_dir, on_event, fix)
    for issue in result.issues:
        issue.title = UI_PAYLOAD + issue.title
        issue.description = UI_PAYLOAD
        issue.page_url = issue.page_url + "#" + UI_PAYLOAD
    for fix_ in result.fixes:
        fix_.explanation = UI_PAYLOAD
        fix_.verification_note = UI_PAYLOAD
    result.notes.append(UI_PAYLOAD)
    return result


class LiveServer:
    """The FastAPI app on a real port, so a real browser can load the web UI."""

    def __init__(self, settings: Settings) -> None:
        self.port = free_port()
        app = create_app(settings, runner=hostile_runner)
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> LiveServer:
        self.thread.start()
        deadline = time.monotonic() + 20
        while not self.server.started:
            if time.monotonic() > deadline:
                raise TimeoutError("server did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=20)

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"


@pytest.fixture
def live(tmp_path: Path) -> Iterator[LiveServer]:
    settings = make_test_settings().model_copy(
        update={
            "database_path": tmp_path / "db.sqlite",
            "data_dir": tmp_path / "scans",
            "max_pages_per_scan": 1,
            "keyboard_enabled": False,
        }
    )
    with LiveServer(settings) as server:
        yield server


async def check_rendered(page: Page, url: str, expect_text: str) -> None:
    """Load ``url`` and prove no payload turned into markup or ran."""
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    await page.add_init_script(
        "window.__cspViolations = [];"
        "document.addEventListener('securitypolicyviolation',"
        " (e) => window.__cspViolations.push(e.violatedDirective + ' ' + e.blockedURI));"
    )
    await page.goto(url)
    await page.wait_for_function(
        "(text) => document.body && document.body.innerText.includes(text)", arg=expect_text
    )
    injected = await page.eval_on_selector_all(INJECTED_DOM, "els => els.map(e => e.outerHTML)")
    assert injected == [], f"payload became markup on {url}: {injected}"
    assert await page.evaluate("window.__cspViolations") == [], url  # nothing even tried to run
    assert not [e for e in errors if "xss" in e], errors
    html = await page.content()
    assert_no_raw_payload(html, url)


async def test_hostile_page_is_inert_everywhere(site_server: SiteServer, live: LiveServer) -> None:
    import httpx

    target = site_server.url("/xss.html") + "?q=" + quote('"><script>xssUrl()</script>')
    async with httpx.AsyncClient(timeout=30) as http:
        response = await http.post(
            live.url("/api/scans"), json={"url": target, "fix": True, "use_llm": False}
        )
        assert response.status_code == 202, response.text
        scan_id = response.json()["id"]
        for _ in range(240):
            view = (await http.get(live.url(f"/api/scans/{scan_id}"))).json()
            if view["scan"]["status"] in {"done", "failed"}:
                break
            await _sleep(0.5)
        assert view["scan"]["status"] == "done", view["scan"]["error"]
        result = view["result"]
        snippets = " ".join(i["html_snippet"] for i in result["issues"])
        assert "xssInput" in snippets  # the hostile markup really reached the results
        assert "xssTitle" in (result["pages"][0]["title"] or "")

        # HTML report: escaped text, no live markup.
        report = await http.get(live.url(f"/api/scans/{scan_id}/report.html"))
        assert_no_raw_payload(report.text, "report.html")
        assert "xssInput" in report.text and "xssButton" in report.text  # shown, as text
        assert "script-src" not in report.headers["content-security-policy"]  # no scripts at all

        # JSON export and history: data, never served as HTML.
        export = await http.get(live.url(f"/api/scans/{scan_id}/report.json"))
        assert export.headers["content-type"].startswith("application/json")
        assert export.headers["x-content-type-options"] == "nosniff"
        assert export.headers["content-disposition"].startswith("attachment")
        assert "xssInput" in export.text
        history = await http.get(live.url("/api/scans"))
        assert history.headers["content-type"].startswith("application/json")
        assert history.headers["x-content-type-options"] == "nosniff"
        assert "xssUrl" in history.text

    settings = make_test_settings()
    async with async_playwright() as playwright:
        browser = await launch_browser(playwright, settings)
        try:
            views = {
                f"/#/scans/{scan_id}": "xssUi()",  # shown as text, not run
                "/#/history": "xssUrl",
                f"/api/scans/{scan_id}/report.html": "xssUi()",
            }
            for path, expect_text in views.items():
                context = await browser.new_context()
                page = await context.new_page()
                await check_rendered(page, live.url(path), expect_text)
                await context.close()
        finally:
            await browser.close()


def test_llm_text_in_report_is_escaped() -> None:
    """Model output (explanations, fix text) is untrusted too."""
    from accessagent.agents.fix_agent import AttributeValue, ProposedFix, build_llm_fix
    from accessagent.models import Issue, Severity

    issue = Issue(
        id="i1",
        page_url="https://a.test/",
        rule_id="image-alt",
        wcag_criteria=["1.1.1"],
        wcag_level="A",
        severity=Severity.SERIOUS,
        selector="img",
        html_snippet="<img>",
        title="t",
        description="d",
        source="axe",
    )
    proposal = ProposedFix(
        ref="i1",
        can_fix=True,
        attributes=[AttributeValue(name="alt", value='"><script>xssModel()</script>')],
        explanation="<img src=x onerror=xssModel()>",
    )
    fix = build_llm_fix(issue, {"found": True, "tag": "img", "attrs": {}}, proposal)
    assert fix is not None
    assert_no_raw_payload(fix.fix_code, "fix_code")


async def _sleep(seconds: float) -> None:
    import asyncio

    await asyncio.sleep(seconds)
