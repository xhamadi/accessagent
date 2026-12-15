"""Shared fixtures: a local HTTP server for the fixture site and test settings."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from accessagent.config import Settings

SITE_DIR = Path(__file__).parent / "fixtures" / "site"

REDIRECTS = {
    "/old-page": "/moved-target.html",
    "/redirect-private": "http://10.255.255.1/admin",
    # Another host name for the same server: counts as a different site.
    "/redirect-offsite": "http://localhost:{port}/index.html",
}

# Generated responses for the browser sandbox tests.
SPECIAL = {
    "/attachment": (
        b"secret file contents",
        {"Content-Type": "application/octet-stream",
         "Content-Disposition": 'attachment; filename="report.exe"'},
    ),
    "/big.bin": (b"0" * (2 * 1024 * 1024), {"Content-Type": "application/octet-stream"}),
}  # fmt: skip


@dataclass
class SiteServer:
    base_url: str
    requests: list[tuple[float, str]] = field(default_factory=list)

    def url(self, path: str = "/") -> str:
        return self.base_url + path

    @property
    def paths(self) -> list[str]:
        return [path for _, path in self.requests]

    def times_for(self, path: str) -> list[float]:
        return [t for t, p in self.requests if p == path]


class _Handler(SimpleHTTPRequestHandler):
    server_state: SiteServer

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        self.server_state.requests.append((time.monotonic(), path))
        if path in REDIRECTS:
            self.send_response(302)
            port = self.server.server_address[1]
            self.send_header("Location", REDIRECTS[path].format(port=port))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path in SPECIAL:
            body, headers = SPECIAL[path]
            self.send_response(200)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.endswith((".txt", ".xml")):
            self._send_templated(path)
            return
        super().do_GET()

    def _send_templated(self, path: str) -> None:
        file = SITE_DIR / path.lstrip("/")
        if not file.is_file():
            self.send_error(404)
            return
        body = file.read_text(encoding="utf-8").replace("{{BASE}}", self.server_state.base_url)
        data = body.encode("utf-8")
        self.send_response(200)
        ctype = "text/plain" if path.endswith(".txt") else "application/xml"
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def serve_site(port: int = 0) -> Iterator[SiteServer]:
    """Serve tests/fixtures/site on 127.0.0.1 (random port by default); record every request."""
    state = SiteServer(base_url="")
    handler_cls = type("Handler", (_Handler,), {"server_state": state})
    httpd = ThreadingHTTPServer(("127.0.0.1", port), partial(handler_cls, directory=str(SITE_DIR)))
    state.base_url = f"http://127.0.0.1:{httpd.server_address[1]}"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture
def site_server() -> Iterator[SiteServer]:
    """A fresh fixture-site server per test (so request logs are not shared)."""
    with serve_site() as state:
        yield state


@pytest.fixture(autouse=True)
def _no_real_llm(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never call a real LLM: environment variables override the local .env file.

    Only tests marked ``live`` (run with ``pytest -m live``) keep the real configuration.
    """
    if request.node.get_closest_marker("live"):
        return
    monkeypatch.setenv("LLM_ENABLED", "false")
    monkeypatch.setenv("LLM_CACHE_ENABLED", "false")
    for var in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(var, "")


def make_test_settings() -> Settings:
    """Browser-test settings: channel from local .env, plus fast localhost-friendly limits.

    The LLM is always off and no API key is kept, even in module-scoped fixtures that run
    before the per-test ``_no_real_llm`` guard. Tests that need the vision auditor enable it
    and pass a fake provider.
    """
    return Settings().model_copy(
        update={
            "llm_enabled": False,
            "llm_cache_enabled": False,
            "gemini_api_key": None,
            "groq_api_key": None,
            "allow_localhost": True,
            "crawl_delay_seconds": 0.0,
            "scan_timeout_seconds": 60.0,
            "page_timeout_seconds": 15.0,
            "max_pages_per_scan": 20,
        }
    )


@pytest.fixture
def test_settings() -> Settings:
    return make_test_settings()
