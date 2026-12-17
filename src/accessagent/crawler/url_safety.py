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


# One public message for both reasons: two different messages would tell a visitor whether an
# internal host name exists (security review finding 7, re-check). Details go to the log only.
NOT_REACHABLE = "the host cannot be resolved to a public internet address"
UNRESOLVABLE = NOT_REACHABLE
NOT_PUBLIC = NOT_REACHABLE


class UnsafeUrlError(ValueError):
    """Raised when a URL must not be requested.

    ``str(exc)`` has the details (for logs). ``public`` is safe to show to API users and in
    scan results: it never contains what a host name resolved to, so the server's DNS
    resolver cannot be used to look up internal names.
    """

    def __init__(self, message: str, public: str | None = None) -> None:
        super().__init__(message)
        self.public = public or message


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


NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")
IPV4_COMPATIBLE = ipaddress.IPv6Network("::/96")


def embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 address carries (mapped, NAT64, 6to4, Teredo, compatible)."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip in NAT64_PREFIX or ip in IPV4_COMPATIBLE:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]  # (server, client): the client is the address that gets reached
    return None


def is_public_ip(ip: IPAddress) -> bool:
    """True only for globally routable unicast addresses, including any IPv4 they embed."""
    if isinstance(ip, ipaddress.IPv6Address):
        inner = embedded_ipv4(ip)
        if inner is not None and not is_public_ip(inner):
            return False
        if ip.is_site_local or ip.is_reserved or ip.is_unspecified:
            return False
    return ip.is_global and not ip.is_multicast


def parse_ipv4_number(host: str) -> ipaddress.IPv4Address | None:
    """Decode the IPv4 forms a browser accepts (WHATWG URL standard), or None for a name.

    ``2130706433``, ``0x7f000001``, ``0177.0.0.1``, ``127.1`` and ``0x7f.1`` are all 127.0.0.1
    to a browser, so they are decoded here instead of trusting the system resolver.
    """
    parts = host.split(".")
    if parts and parts[-1] == "":
        parts.pop()
    if not 1 <= len(parts) <= 4:
        return None
    numbers: list[int] = []
    for part in parts:
        if not part:
            return None
        base, digits = 10, part
        if part[:2].lower() == "0x":
            base, digits = 16, part[2:] or "0"
        elif len(part) > 1 and part.startswith("0"):
            base, digits = 8, part[1:]
        try:
            numbers.append(int(digits, base))
        except ValueError:
            return None
    if any(n > 255 for n in numbers[:-1]) or numbers[-1] >= 256 ** (5 - len(numbers)):
        return None
    value = numbers[-1]
    for index, number in enumerate(numbers[:-1]):
        value += number << (8 * (3 - index))
    return ipaddress.IPv4Address(value)


def _literal_ip(host: str) -> str | None:
    """The address an IP-literal host stands for (IPv6 or any IPv4 form), or None for a name."""
    try:
        return str(_parse_ip(host))
    except ValueError:
        pass
    ipv4 = parse_ipv4_number(host)
    return str(ipv4) if ipv4 is not None else None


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
        literal = _literal_ip(host)
        addresses = (literal,) if literal is not None else self._resolve(host)
        self._check_addresses(host, addresses)

    async def check_async(self, url: str) -> None:
        """Async variant of :meth:`check`; DNS resolution runs in a worker thread."""
        host = self._check_syntax(url)
        literal = _literal_ip(host)
        if literal is None and host not in self._cache:
            await asyncio.to_thread(self._resolve, host)
        addresses = (literal,) if literal is not None else self._resolve(host)
        self._check_addresses(host, addresses)

    def is_allowed(self, url: str) -> bool:
        try:
            self.check(url)
        except UnsafeUrlError:
            return False
        return True

    def _check_syntax(self, url: str) -> str:
        if url != url.strip():
            raise UnsafeUrlError("URL has leading or trailing whitespace")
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
                raise UnsafeUrlError(f"cannot resolve host {host!r}: {exc}", UNRESOLVABLE) from exc
            if not addresses:
                raise UnsafeUrlError(f"host {host!r} resolved to no addresses", UNRESOLVABLE)
            self._cache[host] = addresses
        return self._cache[host]

    def _check_addresses(self, host: str, addresses: Iterable[str]) -> None:
        for text in addresses:
            try:
                ip = _parse_ip(text)
            except ValueError as exc:
                raise UnsafeUrlError(
                    f"host {host!r} resolved to invalid address {text!r}", UNRESOLVABLE
                ) from exc
            if is_public_ip(ip):
                continue
            if self.allow_localhost and _is_loopback(ip):
                continue
            raise UnsafeUrlError(f"host {host!r} resolves to non-public address {ip}", NOT_PUBLIC)
