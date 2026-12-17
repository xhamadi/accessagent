"""Abuse limits of the public web API: LLM budget, proxy headers, queue fairness."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from accessagent.api.app import create_app
from accessagent.api.manager import RateLimitedError, RateLimiter, WorkerTimeBudget
from accessagent.models import LLMUsage
from test_api import (
    fake_result,
    make_settings,
    resolver_public,  # noqa: F401 - fixture used via usefixtures
    wait_done,
)

pytestmark = pytest.mark.usefixtures("resolver_public")

URL = {"url": "https://example.com"}


class BudgetRunner:
    """Fake scan that records the LLM limits it got and 'uses' some calls."""

    def __init__(self, used: int | None = None) -> None:
        self.used = used
        self.calls: list[dict] = []

    async def __call__(self, url, settings, scan_id, scan_dir, on_event, fix):
        self.calls.append({"llm": settings.llm_enabled, "cap": settings.llm_max_calls_per_scan})
        result = fake_result(url, scan_id)
        if settings.llm_enabled:
            used = settings.llm_max_calls_per_scan if self.used is None else self.used
            result.llm = LLMUsage(provider="fake", calls=used)
        else:
            result.llm = None
        return result


def budget_client(tmp_path: Path, runner: BudgetRunner, **update) -> TestClient:
    base = {
        "llm_max_calls_per_scan": 10,
        "api_llm_calls_per_day": 25,
        "api_llm_calls_per_day_per_ip": 20,
        "api_scans_per_hour_per_ip": 100,
        "trust_proxy_headers": True,
    }
    return TestClient(create_app(make_settings(tmp_path, **(base | update)), runner=runner))


def scan(client: TestClient, ip: str, **body) -> dict:
    response = client.post("/api/scans", json=URL | body, headers={"X-Forwarded-For": ip})
    assert response.status_code == 202, response.text
    return wait_done(client, response.json()["id"])


def test_one_ip_cannot_use_more_than_its_daily_llm_share(tmp_path: Path) -> None:
    runner = BudgetRunner()
    with budget_client(tmp_path, runner) as client:
        scan(client, "203.0.113.1")
        scan(client, "203.0.113.1")
        third = scan(client, "203.0.113.1")
    assert [c["llm"] for c in runner.calls] == [True, True, False]
    assert third["scan"]["options"]["llm"] is False
    assert "daily" in third["scan"]["options"]["llm_note"]


def test_server_wide_daily_llm_budget_and_partial_cap(tmp_path: Path) -> None:
    runner = BudgetRunner()
    with budget_client(tmp_path, runner) as client:
        scan(client, "203.0.113.1")
        scan(client, "203.0.113.2")
        scan(client, "203.0.113.3")  # only 5 calls left today
        scan(client, "203.0.113.4")  # nothing left
    assert [(c["llm"], c["cap"]) for c in runner.calls[2:]] == [(True, 5), (False, 0)]


def test_unused_calls_are_returned_and_usage_survives_a_restart(tmp_path: Path) -> None:
    runner = BudgetRunner(used=2)
    with budget_client(tmp_path, runner) as client:
        for _ in range(4):
            scan(client, "203.0.113.1")  # 4 x 2 = 8 calls used, not 4 x 10
        remaining = client.get("/api/config").json()["llm_calls_left_today"]
    assert remaining == 17
    with budget_client(tmp_path, runner) as client:
        assert client.get("/api/config").json()["llm_calls_left_today"] == 17
    assert all(c["llm"] for c in runner.calls)


def test_spoofed_forwarded_for_does_not_dodge_the_ip_limit(tmp_path: Path) -> None:
    runner = BudgetRunner()
    with budget_client(tmp_path, runner, api_scans_per_hour_per_ip=2) as client:
        for fake in ("1.1.1.1", "2.2.2.2"):
            # The client writes the first entry; the trusted proxy appends the real address.
            response = client.post(
                "/api/scans", json=URL, headers={"X-Forwarded-For": f"{fake}, 203.0.113.9"}
            )
            assert response.status_code == 202
            wait_done(client, response.json()["id"])
        response = client.post(
            "/api/scans", json=URL, headers={"X-Forwarded-For": "3.3.3.3, 203.0.113.9"}
        )
    assert response.status_code == 429


def test_forwarded_for_is_ignored_without_a_trusted_proxy(tmp_path: Path) -> None:
    runner = BudgetRunner()
    with budget_client(
        tmp_path, runner, trust_proxy_headers=False, api_scans_per_hour_per_ip=1
    ) as client:
        scan(client, "1.1.1.1")
        response = client.post("/api/scans", json=URL, headers={"X-Forwarded-For": "2.2.2.2"})
    assert response.status_code == 429


class SlowRunner(BudgetRunner):
    def __init__(self) -> None:
        super().__init__()
        import threading

        self.release = threading.Event()

    async def __call__(self, *args):
        import asyncio

        await asyncio.to_thread(self.release.wait, 30)
        return await super().__call__(*args)


def test_one_ip_cannot_fill_the_queue(tmp_path: Path) -> None:
    runner = SlowRunner()
    with budget_client(tmp_path, runner, api_max_queued_scans=5, api_max_queued_per_ip=2) as client:
        headers = {"X-Forwarded-For": "203.0.113.1"}
        codes = [client.post("/api/scans", json=URL, headers=headers).status_code for _ in range(3)]
        other = client.post("/api/scans", json=URL, headers={"X-Forwarded-For": "203.0.113.2"})
        runner.release.set()
    assert codes == [202, 202, 429]
    assert other.status_code == 202


def test_rate_limiter_forgets_idle_clients() -> None:
    now = [0.0]
    limiter = RateLimiter(5, clock=lambda: now[0])
    for n in range(100):
        limiter.check(f"client-{n}")
    now[0] = 4000
    limiter.check("new")
    assert len(limiter._hits) == 1


def test_llm_option_is_ignored_when_the_server_disallows_it(tmp_path: Path) -> None:
    runner = BudgetRunner()
    with budget_client(tmp_path, runner, api_allow_llm=False) as client:
        scan(client, "203.0.113.1", use_llm=True)
    assert runner.calls == [{"llm": False, "cap": 0}]


@pytest.mark.parametrize("pages", [0, 1001, -5])
def test_out_of_range_page_counts_are_rejected(tmp_path: Path, pages: int) -> None:
    with budget_client(tmp_path, BudgetRunner()) as client:
        response = client.post("/api/scans", json=URL | {"max_pages": pages})
    assert response.status_code == 422


def test_worker_time_budget_window() -> None:
    """Regression (security review finding 6): slow scans count against the client."""
    now = [0.0]
    budget = WorkerTimeBudget(600, clock=lambda: now[0])
    budget.check("a")
    budget.add("a", 400)
    budget.check("a")
    budget.add("a", 300)
    with pytest.raises(RateLimitedError) as info:
        budget.check("a")
    assert 0 < info.value.retry_after <= 3601
    budget.check("b")  # other clients are not affected
    now[0] = 3700.0
    budget.check("a")  # the window has moved on


def test_api_refuses_a_client_that_used_its_scan_time(tmp_path: Path) -> None:
    runner = BudgetRunner()
    with budget_client(tmp_path, runner, api_scan_seconds_per_hour_per_ip=60) as client:
        scan(client, "203.0.113.1")
        manager = client.app.state.manager
        assert 0 <= manager.worker_time.used("203.0.113.1") < 60  # the real scan was counted
        manager.worker_time.add("203.0.113.1", 120)
        refused = client.post("/api/scans", json=URL, headers={"X-Forwarded-For": "203.0.113.1"})
        assert refused.status_code == 429
        assert "scan time" in refused.json()["detail"]
        scan(client, "203.0.113.2")


def test_refused_addresses_do_not_reveal_internal_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (security review finding 7): the API was an oracle for internal names."""
    from accessagent.crawler import url_safety

    def resolve(host: str) -> list[str]:
        if host == "db.corp.internal":
            return ["10.20.30.40"]
        raise OSError(11001, "getaddrinfo failed")

    monkeypatch.setattr(url_safety, "system_resolver", resolve)
    runner = BudgetRunner()
    with budget_client(tmp_path, runner, api_scans_per_hour_per_ip=2) as client:
        answers = [
            client.post(
                "/api/scans",
                json={"url": f"https://{host}/"},
                headers={"X-Forwarded-For": "203.0.113.9"},
            )
            for host in ("db.corp.internal", "nothing.corp.internal", "db.corp.internal")
        ]
    assert [a.status_code for a in answers] == [400, 400, 429]  # refusals count as requests
    private, unknown = answers[0].json()["detail"], answers[1].json()["detail"]
    assert "10.20" not in private and "11001" not in unknown
    # Re-check: one message for both, so the API does not reveal whether an internal name exists.
    assert private == unknown
    assert runner.calls == []


def test_ipv6_clients_share_limits_per_56(tmp_path: Path) -> None:
    """Regression (finding 8 and its re-check): one IPv6 home user usually has a whole /56."""
    runner = BudgetRunner()
    with budget_client(tmp_path, runner, api_scans_per_hour_per_ip=2) as client:
        codes = [
            client.post(
                "/api/scans", json=URL, headers={"X-Forwarded-For": f"2001:db8:1:2::{n:x}"}
            ).status_code
            for n in (1, 2)
        ]
        # A different /64 of the same /56 is the same user.
        codes.append(
            client.post(
                "/api/scans", json=URL, headers={"X-Forwarded-For": "2001:db8:1:ff::1"}
            ).status_code
        )
        other = client.post(
            "/api/scans", json=URL, headers={"X-Forwarded-For": "2001:db8:1:100::1"}
        )
    assert codes == [202, 202, 429]
    assert other.status_code == 202


@pytest.mark.parametrize(
    ("hops", "header", "expected"),
    [
        (1, "1.1.1.1, 203.0.113.9", "203.0.113.9"),
        (2, "1.1.1.1, 203.0.113.9, 10.0.0.2", "203.0.113.9"),
        (2, "10.0.0.2", "testclient"),  # too few entries: the direct peer is used
        (1, "::ffff:203.0.113.9", "203.0.113.9"),
        (1, "2001:db8::abcd", "2001:db8::/56"),
    ],
)
def test_client_key_with_proxy_hops(hops: int, header: str, expected: str) -> None:
    from starlette.requests import Request

    from accessagent.api.app import client_key
    from accessagent.config import Settings

    scope = {
        "type": "http",
        "headers": [(b"x-forwarded-for", header.encode())],
        "client": ("testclient", 50000),
    }
    settings = Settings(trust_proxy_headers=True, trusted_proxy_hops=hops)
    assert client_key(Request(scope), settings) == expected


def test_client_address_check_is_logged_at_debug_only(caplog: pytest.LogCaptureFixture) -> None:
    """The deployment check (docs/DEPLOY.md) reads this line; it must not appear at INFO."""
    from starlette.requests import Request

    from accessagent.api.app import client_key
    from accessagent.config import Settings

    scope = {
        "type": "http",
        "headers": [(b"x-forwarded-for", b"198.51.100.7, 10.0.0.2")],
        "client": ("10.0.0.3", 50000),
    }
    settings = Settings(trust_proxy_headers=True, trusted_proxy_hops=2)
    with caplog.at_level("INFO", logger="accessagent.api.app"):
        client_key(Request(scope), settings)
    assert "Client address check" not in caplog.text
    with caplog.at_level("DEBUG", logger="accessagent.api.app"):
        assert client_key(Request(scope), settings) == "198.51.100.7"
    assert "Client address check" in caplog.text and "limit key=198.51.100.7" in caplog.text


def test_worker_time_budget_forgets_clients_that_do_not_return() -> None:
    """Re-check N4: keys of clients that never came back stayed in memory for ever."""
    now = [0.0]
    budget = WorkerTimeBudget(600, clock=lambda: now[0])
    for n in range(1000):
        budget.add(f"2001:db8:{n:x}::/56", 10)
    now[0] = 2 * WorkerTimeBudget.WINDOW
    budget.add("203.0.113.9", 10)
    assert list(budget._used) == ["203.0.113.9"]
