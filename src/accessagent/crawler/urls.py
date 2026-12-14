"""URL helpers: normalisation, same-site checks and non-HTML detection."""

from __future__ import annotations

from pathlib import PurePosixPath
from urllib.parse import urljoin, urlsplit, urlunsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}

NON_HTML_EXTENSIONS = frozenset(
    {
        ".pdf", ".zip", ".gz", ".tar", ".rar", ".7z", ".exe", ".msi", ".dmg", ".apk",
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp", ".tif", ".tiff", ".avif",
        ".mp3", ".mp4", ".wav", ".ogg", ".webm", ".mov", ".avi",
        ".css", ".js", ".mjs", ".json", ".xml", ".txt", ".csv", ".rss", ".atom",
        ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods",
        ".woff", ".woff2", ".ttf", ".otf", ".eot",
    }
)  # fmt: skip


def normalize_url(url: str, base: str | None = None) -> str | None:
    """Return a canonical absolute http(s) URL, or None if it cannot be crawled.

    Resolves relative URLs against ``base``, lower-cases scheme and host, drops the fragment
    and default ports, and turns an empty path into ``/``. The query string is kept.
    """
    absolute = urljoin(base, url.strip()) if base else url.strip()
    try:
        parts = urlsplit(absolute)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.hostname:
        return None
    host = parts.hostname.rstrip(".").lower()
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = host if port in (None, _DEFAULT_PORTS[scheme]) else f"{host}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def site_key(url: str) -> str:
    """Host used for the same-site check; ``www.`` is ignored and the port must match."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    port = parts.port or _DEFAULT_PORTS.get(parts.scheme.lower())
    return f"{host}:{port}" if port not in (80, 443) else host


def is_same_site(url: str, start_url: str) -> bool:
    """True if ``url`` is on the same host as ``start_url`` (treating ``www.`` as equal)."""
    return site_key(url) == site_key(start_url)


def has_non_html_extension(url: str) -> bool:
    """True if the URL path ends with an extension that is clearly not a web page."""
    suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
    return suffix in NON_HTML_EXTENSIONS
