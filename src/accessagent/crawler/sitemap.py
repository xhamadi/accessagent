"""sitemap.xml discovery (plain or gzipped, including sitemap index files)."""

from __future__ import annotations

import gzip
import logging
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit, urlunsplit

import httpx

from accessagent.crawler.fetch import FetchError, safe_get
from accessagent.crawler.url_safety import UrlSafetyChecker

logger = logging.getLogger(__name__)

SITEMAP_MAX_BYTES = 5 * 1024 * 1024
MAX_SITEMAP_FILES = 5


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_sitemap(content: bytes) -> tuple[list[str], list[str]]:
    """Parse sitemap XML. Returns ``(page_urls, nested_sitemap_urls)``.

    Invalid XML yields two empty lists. Python's expat (3.11+) protects against
    entity-expansion ("billion laughs") attacks, and input size is capped by the caller.
    """
    if content[:2] == b"\x1f\x8b":
        try:
            content = gzip.decompress(content)
        except (OSError, EOFError):
            return [], []
        if len(content) > SITEMAP_MAX_BYTES:
            return [], []
    try:
        root = ET.fromstring(content)  # noqa: S314 - size-capped, expat guards entity expansion
    except ET.ParseError:
        return [], []

    kind = _local_name(root.tag)
    locs = [
        (el.text or "").strip()
        for el in root.iter()
        if _local_name(el.tag) == "loc" and (el.text or "").strip()
    ]
    if kind == "sitemapindex":
        return [], locs
    if kind == "urlset":
        return locs, []
    return [], []


def default_sitemap_url(site_url: str) -> str:
    parts = urlsplit(site_url)
    return urlunsplit((parts.scheme, parts.netloc, "/sitemap.xml", "", ""))


async def discover_sitemap_urls(
    client: httpx.AsyncClient,
    sitemap_urls: list[str],
    checker: UrlSafetyChecker,
    *,
    limit: int,
) -> list[str]:
    """Collect up to ``limit`` page URLs from the given sitemaps (following index files)."""
    queue = list(dict.fromkeys(sitemap_urls))
    seen: set[str] = set()
    pages: list[str] = []
    while queue and len(seen) < MAX_SITEMAP_FILES and len(pages) < limit:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            result = await safe_get(client, url, checker, max_bytes=SITEMAP_MAX_BYTES)
        except FetchError as exc:
            logger.debug("Sitemap %s not available: %s", url, exc)
            continue
        if result.status_code != 200:
            continue
        found, nested = parse_sitemap(result.content)
        pages.extend(found)
        queue.extend(nested)
    return list(dict.fromkeys(pages))[:limit]
