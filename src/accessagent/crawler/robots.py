"""robots.txt support built on the standard library parser."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from accessagent.crawler.fetch import FetchError, safe_get
from accessagent.crawler.url_safety import UrlSafetyChecker

logger = logging.getLogger(__name__)

ROBOTS_MAX_BYTES = 512 * 1024
ROBOTS_AGENT = "AccessAgent"


class RobotsPolicy:
    """Answers "may we fetch this URL?" for one site, following RFC 9309 status handling."""

    def __init__(self, parser: RobotFileParser, agent: str = ROBOTS_AGENT) -> None:
        self._parser = parser
        self._agent = agent

    @classmethod
    def from_text(cls, text: str, agent: str = ROBOTS_AGENT) -> RobotsPolicy:
        parser = RobotFileParser()
        parser.parse(text.splitlines())
        return cls(parser, agent)

    @classmethod
    def allow_all(cls) -> RobotsPolicy:
        return cls.from_text("")

    @classmethod
    def disallow_all(cls) -> RobotsPolicy:
        parser = RobotFileParser()
        parser.disallow_all = True
        return cls(parser)

    def can_fetch(self, url: str) -> bool:
        return self._parser.can_fetch(self._agent, url)

    def crawl_delay(self) -> float | None:
        delay = self._parser.crawl_delay(self._agent)
        return float(delay) if delay is not None else None

    def sitemaps(self) -> list[str]:
        return list(self._parser.site_maps() or [])


def robots_url_for(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))


async def load_robots(
    client: httpx.AsyncClient, site_url: str, checker: UrlSafetyChecker
) -> RobotsPolicy:
    """Fetch and parse robots.txt for the site of ``site_url``.

    401/403 disallow everything, other 4xx (e.g. 404) allow everything, and 5xx or network
    errors are treated as "disallow all" so we never crawl a site whose rules we cannot read.
    """
    url = robots_url_for(site_url)
    try:
        result = await safe_get(client, url, checker, max_bytes=ROBOTS_MAX_BYTES)
    except FetchError as exc:
        logger.warning("Could not read %s (%s); treating site as disallowed", url, exc)
        return RobotsPolicy.disallow_all()

    status = result.status_code
    if status in (401, 403) or status >= 500:
        logger.info("robots.txt returned %s; crawling is disallowed", status)
        return RobotsPolicy.disallow_all()
    if status >= 400:
        return RobotsPolicy.allow_all()
    return RobotsPolicy.from_text(result.content.decode("utf-8", errors="replace"))
