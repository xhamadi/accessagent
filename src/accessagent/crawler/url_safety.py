"""SSRF protection: decide whether a URL may be requested by the scanner.

A URL is allowed only if it uses http(s), carries no credentials, and *every* IP address its
host resolves to is a public (globally routable) address. Loopback can be allowed explicitly
with ``allow_localhost`` for local testing and the benchmark; other private ranges never are.

Known limitation: the check resolves DNS before the request is made, so a DNS-rebinding
attacker could in theory return a different address to the browser a moment later. In a
deployment this is mitigated by also restricting egress at the network level.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

ALLOWED_SCHEMES = frozenset({"http", "https"})

Resolver = Callable[[str], Iterable[str]]
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class UnsafeUrlError(ValueError):
    """Raised when a URL must not be requested."""


def system_resolver(host: str) -> list[str]:
    """Resolve a host name to all its IP addresses using the operating system."""
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def _parse_ip(text: str) -> IPAddress:
    # Strip an IPv6 zone id such as "fe80::1%eth0".
    return ipaddress.ip_address(text.split("%", 1)[0])


def _is_loopback(ip: IPAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def is_public_ip(ip: IPAddress) -> bool:
    """True only for globally routable unicast addresses."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_public_ip(ip.ipv4_mapped)
    return ip.is_global and not ip.is_multicast


def _is_localhost_name(host: str) -> bool:
    host = host.rstrip(".").lower()
    return host == "localhost" or host.endswith(".localhost")


class UrlSafetyChecker:
    """Validates URLs against the SSRF policy. Resolution results are cached per host."""

    def __init__(self, *, allow_localhost: bool = False, resolver: Resolver | None = None) -> None:
        self.allow_localhost = allow_localhost
        self._resolver: Resolver = resolver or system_resolver
        self._cache: dict[str, tuple[str, ...]] = {}

    def check(self, url: str) -> None:
        """Raise :class:`UnsafeUrlError` if the URL must not be requested."""
        host = self._check_syntax(url)
        self._check_addresses(host, self._resolve(host))

    async def check_async(self, url: str) -> None:
        """Async variant of :meth:`check`; DNS resolution runs in a worker thread."""
        host = self._check_syntax(url)
        if host not in self._cache:
            await asyncio.to_thread(self._resolve, host)
        self._check_addresses(host, self._resolve(host))

    def is_allowed(self, url: str) -> bool:
        try:
            self.check(url)
        except UnsafeUrlError:
            return False
        return True

    def _check_syntax(self, url: str) -> str:
        try:
            parts = urlsplit(url)
            _ = parts.port  # raises ValueError for an invalid port
        except ValueError as exc:
            raise UnsafeUrlError(f"malformed URL: {exc}") from exc
        if parts.scheme.lower() not in ALLOWED_SCHEMES:
            raise UnsafeUrlError(f"scheme {parts.scheme or '(none)'!r} is not allowed")
        if parts.username is not None or parts.password is not None:
            raise UnsafeUrlError("URLs with embedded credentials are not allowed")
        host = (parts.hostname or "").rstrip(".").lower()
        if not host:
            raise UnsafeUrlError("URL has no host")
        if _is_localhost_name(host) and not self.allow_localhost:
            raise UnsafeUrlError(f"host {host!r} is localhost")
        return host

    def _resolve(self, host: str) -> tuple[str, ...]:
        if host not in self._cache:
            try:
                addresses = tuple(self._resolver(host))
            except (OSError, UnicodeError) as exc:
                raise UnsafeUrlError(f"cannot resolve host {host!r}: {exc}") from exc
            if not addresses:
                raise UnsafeUrlError(f"host {host!r} resolved to no addresses")
            self._cache[host] = addresses
        return self._cache[host]

    def _check_addresses(self, host: str, addresses: Iterable[str]) -> None:
        for text in addresses:
            try:
                ip = _parse_ip(text)
            except ValueError as exc:
                raise UnsafeUrlError(f"host {host!r} resolved to invalid address {text!r}") from exc
            if is_public_ip(ip):
                continue
            if self.allow_localhost and _is_loopback(ip):
                continue
            raise UnsafeUrlError(f"host {host!r} resolves to non-public address {ip}")
