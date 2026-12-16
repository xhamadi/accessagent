"""Unit tests for URL helpers, robots.txt rules, sitemap parsing and the safe fetcher."""

from __future__ import annotations

import gzip
import io
import tracemalloc

import httpx
import pytest

from accessagent.crawler.fetch import FetchError, safe_get
from accessagent.crawler.robots import RobotsPolicy, load_robots, robots_url_for
from accessagent.crawler.sitemap import SITEMAP_MAX_BYTES, gunzip_capped, parse_sitemap
from accessagent.crawler.url_safety import UrlSafetyChecker
from accessagent.crawler.urls import has_non_html_extension, is_same_site, normalize_url

# --- URLs -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "base", "expected"),
    [
        ("HTTPS://Example.COM", None, "https://example.com/"),
        ("https://example.com:443/a#frag", None, "https://example.com/a"),
        ("http://example.com:8080/a?x=1", None, "http://example.com:8080/a?x=1"),
        ("contact.html#form", "https://example.com/dir/", "https://example.com/dir/contact.html"),
        ("/x", "https://example.com/dir/page", "https://example.com/x"),
        ("mailto:a@example.com", None, None),
        ("javascript:void(0)", None, None),
        ("http://[::1]:8000/", None, "http://[::1]:8000/"),
    ],
)
def test_normalize_url(url: str, base: str | None, expected: str | None) -> None:
    assert normalize_url(url, base) == expected


def test_same_site() -> None:
    assert is_same_site("https://www.example.com/a", "https://example.com/")
    assert is_same_site("http://example.com/a", "https://example.com/")
    assert not is_same_site("https://shop.example.com/", "https://example.com/")
    assert not is_same_site("http://127.0.0.1:9000/", "http://127.0.0.1:8000/")
    assert is_same_site("http://127.0.0.1:8000/a", "http://127.0.0.1:8000/")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/report.PDF", True),
        ("https://example.com/img/logo.png?v=2", True),
        ("https://example.com/about", False),
        ("https://example.com/about.html", False),
        ("https://example.com/", False),
    ],
)
def test_non_html_extension(url: str, expected: bool) -> None:
    assert has_non_html_extension(url) is expected


# --- robots.txt ---------------------------------------------------------------------------

ROBOTS = """
User-agent: *
Disallow: /private/
Crawl-delay: 2

User-agent: AccessAgent
Disallow: /no-agents/
Crawl-delay: 3

Sitemap: https://example.com/sitemap.xml
"""


def test_robots_rules_for_our_agent() -> None:
    policy = RobotsPolicy.from_text(ROBOTS)
    assert policy.can_fetch("https://example.com/private/x")  # our own group applies
    assert not policy.can_fetch("https://example.com/no-agents/x")
    assert policy.crawl_delay() == 3.0
    assert policy.sitemaps() == ["https://example.com/sitemap.xml"]


def test_robots_wildcard_group() -> None:
    policy = RobotsPolicy.from_text("User-agent: *\nDisallow: /private/\n")
    assert not policy.can_fetch("https://example.com/private/x")
    assert policy.can_fetch("https://example.com/public")
    assert policy.crawl_delay() is None


def test_robots_allow_and_disallow_all() -> None:
    assert RobotsPolicy.allow_all().can_fetch("https://example.com/anything")
    assert not RobotsPolicy.disallow_all().can_fetch("https://example.com/")


def test_robots_url_for() -> None:
    assert robots_url_for("https://example.com/a/b?c=1") == "https://example.com/robots.txt"


def _client(handler: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=handler)


def _public_checker() -> UrlSafetyChecker:
    return UrlSafetyChecker(
        resolver=lambda host: ["10.0.0.1"] if host == "internal.example" else ["93.184.215.14"]
    )


@pytest.mark.parametrize(
    ("status", "allowed"),
    [(200, False), (404, True), (403, False), (503, False)],
)
async def test_load_robots_status_handling(status: int, allowed: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="User-agent: *\nDisallow: /\n")

    async with _client(httpx.MockTransport(handler)) as client:
        policy = await load_robots(client, "https://example.com/", _public_checker())
    assert policy.can_fetch("https://example.com/page") is allowed


# --- safe fetch ---------------------------------------------------------------------------


async def test_safe_get_blocks_redirect_to_internal_host() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://internal.example/secret"})

    async with _client(httpx.MockTransport(handler)) as client:
        with pytest.raises(FetchError, match="blocked"):
            await safe_get(
                client, "https://example.com/sitemap.xml", _public_checker(), max_bytes=1000
            )
    assert requested == ["https://example.com/sitemap.xml"]  # internal host never contacted


async def test_safe_get_follows_safe_redirect_and_caps_size() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"Location": "/new"})
        return httpx.Response(200, content=b"x" * 50)

    async with _client(httpx.MockTransport(handler)) as client:
        result = await safe_get(client, "https://example.com/old", _public_checker(), max_bytes=100)
        assert result.url == "https://example.com/new"
        assert result.content == b"x" * 50
        with pytest.raises(FetchError, match="larger"):
            await safe_get(client, "https://example.com/old", _public_checker(), max_bytes=10)


# --- sitemaps -----------------------------------------------------------------------------

URLSET = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc> https://example.com/a </loc></url>
  <url><loc>https://example.com/b</loc><lastmod>2026-01-01</lastmod></url>
</urlset>"""

INDEX = b"""<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.com/sitemap-1.xml</loc></sitemap>
</sitemapindex>"""


def test_parse_urlset() -> None:
    assert parse_sitemap(URLSET) == (["https://example.com/a", "https://example.com/b"], [])


def test_parse_sitemap_index() -> None:
    assert parse_sitemap(INDEX) == ([], ["https://example.com/sitemap-1.xml"])


def test_parse_gzipped_sitemap() -> None:
    assert parse_sitemap(gzip.compress(URLSET))[0] == [
        "https://example.com/a",
        "https://example.com/b",
    ]


@pytest.mark.parametrize("content", [b"", b"not xml", b"<html><body>404</body></html>"])
def test_parse_invalid_sitemap(content: bytes) -> None:
    assert parse_sitemap(content) == ([], [])


def _gzip_bomb(megabytes: int) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9) as f:
        for _ in range(megabytes):
            f.write(b"\0" * (1 << 20))
    return buf.getvalue()


def test_gzip_bomb_sitemap_is_rejected_without_inflating_it() -> None:
    """Regression (security review finding 1): the cap applies to the decompressed size."""
    bomb = _gzip_bomb(64)  # about 64 KB on the wire, 64 MB inflated
    assert len(bomb) < SITEMAP_MAX_BYTES
    tracemalloc.start()
    try:
        assert parse_sitemap(bomb) == ([], [])
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 3 * SITEMAP_MAX_BYTES


def test_gunzip_capped_limits() -> None:
    data = b"x" * 1000
    assert gunzip_capped(gzip.compress(data), max_bytes=1000) == data
    assert gunzip_capped(gzip.compress(data), max_bytes=999) is None
    assert gunzip_capped(b"\x1f\x8bnot gzip") is None
