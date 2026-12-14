"""Small, SSRF-safe HTTP GET used for robots.txt and sitemaps (not for pages)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from accessagent.crawler.url_safety import UnsafeUrlError, UrlSafetyChecker

logger = logging.getLogger(__name__)

MAX_REDIRECTS = 5


@dataclass(frozen=True)
class FetchResult:
    url: str
    status_code: int
    content: bytes
    content_type: str


class FetchError(Exception):
    """The resource could not be fetched (network error, too large, unsafe redirect...)."""


async def safe_get(
    client: httpx.AsyncClient,
    url: str,
    checker: UrlSafetyChecker,
    *,
    max_bytes: int,
) -> FetchResult:
    """GET ``url``, re-checking URL safety on every redirect hop and capping the body size."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        try:
            await checker.check_async(current)
        except UnsafeUrlError as exc:
            raise FetchError(f"blocked {current}: {exc}") from exc
        try:
            async with client.stream("GET", current, follow_redirects=False) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise FetchError(f"redirect without Location from {current}")
                    current = urljoin(current, location)
                    continue
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise FetchError(f"{current} is larger than {max_bytes} bytes")
                return FetchResult(
                    url=current,
                    status_code=response.status_code,
                    content=bytes(body),
                    content_type=response.headers.get("content-type", ""),
                )
        except httpx.HTTPError as exc:
            raise FetchError(f"request to {current} failed: {exc}") from exc
    raise FetchError(f"too many redirects starting at {url}")
