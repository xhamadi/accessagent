"""SSRF policy tests. A fake resolver is used, so no DNS or network access is needed."""

from __future__ import annotations

import pytest

from accessagent.crawler.url_safety import UnsafeUrlError, UrlSafetyChecker

FAKE_DNS = {
    "public.example": ["93.184.215.14"],
    "public6.example": ["2606:2800:21f:cb07:6820:80da:af6b:8b2c"],
    "rebind.example": ["10.0.0.7"],
    "mixed.example": ["93.184.215.14", "192.168.1.10"],
    "localhost": ["127.0.0.1", "::1"],
}


def fake_resolver(host: str) -> list[str]:
    if host in FAKE_DNS:
        return FAKE_DNS[host]
    try:  # IP literals resolve to themselves
        import ipaddress

        ipaddress.ip_address(host.strip("[]"))
        return [host.strip("[]")]
    except ValueError:
        raise OSError(f"unknown host {host}") from None


@pytest.fixture
def checker() -> UrlSafetyChecker:
    return UrlSafetyChecker(resolver=fake_resolver)


@pytest.fixture
def local_checker() -> UrlSafetyChecker:
    return UrlSafetyChecker(allow_localhost=True, resolver=fake_resolver)


@pytest.mark.parametrize(
    "url",
    [
        "https://public.example/",
        "http://public.example:8080/path?q=1",
        "https://public6.example/",
        "http://93.184.215.14/",
    ],
)
def test_public_urls_are_allowed(checker: UrlSafetyChecker, url: str) -> None:
    checker.check(url)
    assert checker.is_allowed(url)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://public.example/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html,hi",
        "public.example/no-scheme",
        "http://",
        "http://user:pass@public.example/",
        "http://public.example:99999/",
    ],
)
def test_bad_scheme_or_syntax_is_blocked(checker: UrlSafetyChecker, url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        checker.check(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://LOCALHOST.:8000/",
        "http://app.localhost/",
        "http://127.0.0.1/",
        "http://127.10.20.30/",
        "http://[::1]/",
        "http://0.0.0.0/",
        "http://10.1.2.3/",
        "http://172.16.0.1/",
        "http://192.168.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",  # carrier-grade NAT
        "http://224.0.0.1/",  # multicast
        "http://[fc00::1]/",  # unique local
        "http://[fe80::1]/",  # link-local
        "http://[::ffff:127.0.0.1]/",  # IPv4-mapped loopback
        "http://[::ffff:10.0.0.1]/",
        "http://rebind.example/",  # public-looking name, private address
        "http://mixed.example/",  # one private address is enough to block
        "http://does-not-exist.example/",  # unresolvable
    ],
)
def test_internal_targets_are_blocked(checker: UrlSafetyChecker, url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        checker.check(url)


@pytest.mark.parametrize(
    "url",
    ["http://localhost:8000/", "http://127.0.0.1/", "http://[::1]/", "http://[::ffff:127.0.0.1]/"],
)
def test_allow_localhost_permits_loopback(local_checker: UrlSafetyChecker, url: str) -> None:
    local_checker.check(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://10.1.2.3/",
        "http://192.168.0.1/",
        "http://169.254.169.254/",
        "http://rebind.example/",
        "file:///etc/passwd",
    ],
)
def test_allow_localhost_still_blocks_other_private(
    local_checker: UrlSafetyChecker, url: str
) -> None:
    with pytest.raises(UnsafeUrlError):
        local_checker.check(url)


def test_real_resolver_blocks_loopback_literal() -> None:
    # Numeric hosts resolve without DNS, so this uses the real system resolver offline.
    with pytest.raises(UnsafeUrlError):
        UrlSafetyChecker().check("http://127.0.0.1:8080/")


def test_resolution_is_cached() -> None:
    calls: list[str] = []

    def counting(host: str) -> list[str]:
        calls.append(host)
        return ["93.184.215.14"]

    checker = UrlSafetyChecker(resolver=counting)
    checker.check("https://public.example/a")
    checker.check("https://public.example/b")
    assert calls == ["public.example"]


async def test_check_async(checker: UrlSafetyChecker) -> None:
    await checker.check_async("https://public.example/")
    with pytest.raises(UnsafeUrlError):
        await checker.check_async("http://10.0.0.1/")


def no_dns(host: str) -> list[str]:
    raise AssertionError(f"IP literal {host!r} must be checked without DNS")


@pytest.mark.parametrize(
    ("url", "address"),
    [
        ("http://2130706433/", "127.0.0.1"),  # decimal
        ("http://0x7f000001/", "127.0.0.1"),  # hex
        ("http://0177.0.0.1/", "127.0.0.1"),  # octal
        ("http://0x7f.1/", "127.0.0.1"),  # short form with hex
        ("http://127.1/", "127.0.0.1"),
        ("http://0x0a.0xff.0xff.0x01/", "10.255.255.1"),
        ("http://167772161/", "10.0.0.1"),
        ("http://0251.0376.0251.0376/", "169.254.169.254"),  # octal metadata address
        ("http://0xa9fea9fe/", "169.254.169.254"),
        ("http://0/", "0.0.0.0"),  # noqa: S104 - a URL under test, not a bind address
        ("http://10.0.0.1./", "10.0.0.1"),  # trailing dot
    ],
)
def test_ipv4_number_tricks_are_decoded_like_a_browser(url: str, address: str) -> None:
    checker = UrlSafetyChecker(resolver=no_dns)
    with pytest.raises(UnsafeUrlError, match=address.replace(".", r"\.")):
        checker.check(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://[::ffff:7f00:1]/",  # IPv4-mapped, hex form
        "http://[0:0:0:0:0:ffff:127.0.0.1]/",
        "http://[::]/",  # unspecified
        "http://[::127.0.0.1]/",  # IPv4-compatible (deprecated)
        "http://[64:ff9b::a00:1]/",  # NAT64 -> 10.0.0.1
        "http://[64:ff9b::a9fe:a9fe]/",  # NAT64 -> 169.254.169.254
        "http://[2002:a00:1::]/",  # 6to4 -> 10.0.0.1
        "http://[2001:0:4136:e378:8000:63bf:f5ff:fffe]/",  # Teredo, client 10.0.0.1
        "http://[fec0::1]/",  # site-local (deprecated)
        "http://[ff02::1]/",  # multicast
        "http://[::1%25eth0]/",  # zone id
    ],
)
def test_ipv6_forms_that_reach_internal_addresses_are_blocked(url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        UrlSafetyChecker(resolver=no_dns).check(url)


@pytest.mark.parametrize(
    "url",
    [
        "ws://public.example/",
        "wss://public.example/",
        "gopher://public.example/",
        "dict://public.example:11211/",
        "ldap://public.example/",
        "chrome://settings/",
        "view-source:http://public.example/",
        "blob:http://public.example/uuid",
        "about:blank",
        "FILE:///C:/Windows/win.ini",
        "file://server/share/x",
        " http://10.0.0.1/",  # leading space must not hide the host
    ],
)
def test_other_schemes_are_blocked(checker: UrlSafetyChecker, url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        checker.check(url)


def test_public_ipv4_number_forms_are_allowed() -> None:
    checker = UrlSafetyChecker(resolver=no_dns)
    checker.check("http://1572395022/")  # 93.184.215.14 as one number
    checker.check("http://[2606:2800:21f:cb07:6820:80da:af6b:8b2c]/")
