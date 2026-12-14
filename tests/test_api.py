"""Web API with a fake scan runner (no browser, no network)."""

from __future__ import annotations

import ipaddress
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from accessagent.api.app import REPORT_CSP, create_app
from accessagent.api.manager import RateLimitedError, RateLimiter
from accessagent.api.storage import ScanStore
from accessagent.config import Settings
from accessagent.models import Fix, Issue, Page, ScanResult, Severity

XSS = '<script>alert("x")</script>'


def fake_result(url: str, scan_id: str, *, hostile: bool = False) -> ScanResult:
    text = XSS if hostile else "Images must have alternative text"
    issue = Issue(
        id="i1",
        page_url=url,
        rule_id="image-alt",
        wcag_criteria=["1.1.1"],
        wcag_level="A",
        severity=Severity.CRITICAL,
        selector="img" if not hostile else f"img[alt='{XSS}']",
        html_snippet=f"<img src=x onerror=alert(1)>{XSS if hostile else ''}",
        title=text,
        description=text,
        source="axe",
    )
    fix = Fix(
        id="f1",
        issue_id="i1",
        page_url=url,
        rule_id="image-alt",
        wcag_criterion="1.1.1",
        method="llm",
        before_code="<img src=x>",
        fix_code=f'<img src=x alt="{XSS}">' if hostile else '<img src=x alt="Logo">',
        explanation=text,
        status="verified",
        verification_note="axe passes",
    )
    now = datetime.now(UTC)
    return ScanResult(
        scan_id=scan_id,
        target_url=url,
        started_at=now,
        finished_at=now,
        stop_reason="completed",
        max_pages=1,
        browser="fake",
        pages=[Page(url=url, title=text)],
        issues=[issue],
        fixes=[fix],
        agents=["axe", "fix"],
        score=85.0,
        score_after_fixes=100.0,
    )


class FakeRunner:
    def __init__(self, *, hostile: bool = False, fail: bool = False) -> None:
        self.hostile = hostile
        self.fail = fail
        self.calls: list[dict] = []

    async def __call__(self, url, settings, scan_id, scan_dir, on_event, fix):
        self.calls.append(
            {"url": url, "max_pages": settings.max_pages_per_scan, "llm": settings.llm_enabled}
        )
        for stage in ("crawl_audit", "merge", "fix", "verify", "report"):
            on_event({"type": "stage", "stage": stage})
        on_event({"type": "page_done", "url": url, "index": 1, "issues": 1})
        if self.fail:
            raise RuntimeError("C:\\secret\\path exploded")
        return fake_result(url, scan_id, hostile=self.hostile)


def make_settings(tmp_path: Path, **update) -> Settings:
    base = {
        "database_path": tmp_path / "db.sqlite",
        "data_dir": tmp_path / "scans",
        "allow_localhost": False,
        "max_pages_per_scan": 5,
        "api_scans_per_hour_per_ip": 3,
        "llm_enabled": True,
    }
    return Settings().model_copy(update=base | update)


@pytest.fixture
def resolver_public(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend every host name resolves to a public address (no DNS in tests)."""
    from accessagent.crawler import url_safety

    def resolve(host: str) -> list[str]:
        try:
            ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            return ["93.184.215.14"]
        return [host.strip("[]")]  # IP literals resolve to themselves, as in real DNS

    monkeypatch.setattr(url_safety, "system_resolver", resolve)


def client_for(tmp_path: Path, runner: FakeRunner, **update) -> TestClient:
    return TestClient(create_app(make_settings(tmp_path, **update), runner=runner))


def wait_done(client: TestClient, scan_id: str, timeout: float = 10) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        view = client.get(f"/api/scans/{scan_id}").json()
        if view["scan"]["status"] in {"done", "failed"}:
            return view
        time.sleep(0.05)
    raise AssertionError("scan did not finish")


def test_health_and_security_headers(tmp_path: Path) -> None:
    with client_for(tmp_path, FakeRunner()) as client:
        response = client.get("/healthz")
        assert response.json()["status"] == "ok"
        page = client.get("/")
        assert page.status_code == 200
        assert "script-src 'self'" in page.headers["content-security-policy"]
        assert page.headers["x-content-type-options"] == "nosniff"
        assert client.get("/static/app.js").status_code == 200


def test_rejects_private_and_invalid_targets(tmp_path: Path, resolver_public) -> None:
    runner = FakeRunner()
    with client_for(tmp_path, runner) as client:
        for url in ("http://127.0.0.1/", "http://10.0.0.5/", "ftp://example.com/", "not a url"):
            response = client.post("/api/scans", json={"url": url})
            assert response.status_code == 400, url
            assert response.json()["detail"]
    assert runner.calls == []


def test_scan_lifecycle_history_events_and_reports(tmp_path: Path, resolver_public) -> None:
    runner = FakeRunner()
    with client_for(tmp_path, runner) as client:
        response = client.post(
            "/api/scans", json={"url": "https://example.com", "max_pages": 50, "fix": True}
        )
        assert response.status_code == 202
        scan_id = response.json()["id"]
        view = wait_done(client, scan_id)
        assert view["scan"]["status"] == "done"
        assert view["scan"]["score"] == 85.0
        assert view["scan"]["fixes_verified"] == 1
        assert view["result"]["issues"][0]["rule_id"] == "image-alt"
        # server-side page limit wins over the client's request
        assert runner.calls[0]["max_pages"] == 5
        assert view["scan"]["options"]["max_pages"] == 5

        with client.stream("GET", f"/api/scans/{scan_id}/events") as stream:
            body = "".join(stream.iter_text())
        events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
        assert next(e["stage"] for e in events if e["type"] == "stage") == "crawl_audit"
        assert events[-1]["type"] == "done"

        report = client.get(f"/api/scans/{scan_id}/report.html")
        assert report.status_code == 200
        assert report.headers["content-security-policy"] == REPORT_CSP
        assert "Images must have alternative text" in report.text
        download = client.get(f"/api/scans/{scan_id}/report.html?download=true")
        assert "attachment" in download.headers["content-disposition"]
        assert client.get(f"/api/scans/{scan_id}/report.json").json()["scan_id"] == scan_id

        history = client.get("/api/scans").json()
        assert [s["id"] for s in history] == [scan_id]


def test_failed_scan_shows_safe_message(tmp_path: Path, resolver_public) -> None:
    with client_for(tmp_path, FakeRunner(fail=True)) as client:
        scan_id = client.post("/api/scans", json={"url": "https://example.com"}).json()["id"]
        view = wait_done(client, scan_id)
    assert view["scan"]["status"] == "failed"
    assert view["scan"]["error"] == "The scan failed (RuntimeError)."
    assert "secret" not in json.dumps(view)


def test_rate_limit_per_client(tmp_path: Path, resolver_public) -> None:
    with client_for(tmp_path, FakeRunner(), api_scans_per_hour_per_ip=2) as client:
        for _ in range(2):
            scan_id = client.post("/api/scans", json={"url": "https://example.com"}).json()["id"]
            wait_done(client, scan_id)
        response = client.post("/api/scans", json={"url": "https://example.com"})
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0


def test_rate_limiter_window() -> None:
    now = [0.0]
    limiter = RateLimiter(2, clock=lambda: now[0])
    limiter.check("a")
    limiter.check("a")
    limiter.check("b")
    with pytest.raises(RateLimitedError):
        limiter.check("a")
    now[0] = 3601
    limiter.check("a")


def test_llm_can_be_disabled_server_side(tmp_path: Path, resolver_public) -> None:
    runner = FakeRunner()
    with client_for(tmp_path, runner, api_allow_llm=False) as client:
        assert client.get("/api/config").json()["llm_available"] is False
        scan_id = client.post(
            "/api/scans", json={"url": "https://example.com", "use_llm": True}
        ).json()["id"]
        wait_done(client, scan_id)
    assert runner.calls[0]["llm"] is False


def test_unknown_or_malformed_scan_ids(tmp_path: Path) -> None:
    with client_for(tmp_path, FakeRunner()) as client:
        assert client.get("/api/scans/../../etc/passwd").status_code == 404
        assert client.get("/api/scans/20990101-000000-abcdef").status_code == 404
        assert client.get("/api/scans/x/report.html").status_code == 404


def test_hostile_page_content_is_escaped_in_report(tmp_path: Path, resolver_public) -> None:
    with client_for(tmp_path, FakeRunner(hostile=True)) as client:
        scan_id = client.post("/api/scans", json={"url": "https://example.com"}).json()["id"]
        wait_done(client, scan_id)
        report = client.get(f"/api/scans/{scan_id}/report.html").text
    assert "<script>" not in report
    assert "onerror=alert(1)>" not in report
    assert "&lt;script&gt;" in report


def test_store_marks_interrupted_scans_failed(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    store = ScanStore(path)
    store.create("20260101-000000-aaaaaa", "https://a.test/", {"fix": False})
    store.update("20260101-000000-aaaaaa", status="running")
    restarted = ScanStore(path)
    record = restarted.get("20260101-000000-aaaaaa")
    assert record is not None
    assert record.status == "failed"
    assert record.error == "server restarted"
    with pytest.raises(ValueError, match="unknown"):
        restarted.update("20260101-000000-aaaaaa", url="https://evil.test/")
