"""Addresses a customer types in for uptime (F21): only public https names, checked again and pinned."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import httpx
import pytest

from agentzaaheen.core.net import NetError, NetErrorCode, PublicStatusProbe, public_url_problem
from agentzaaheen.core.net.public import Resolver
from agentzaaheen.core.sdk import StatusGetter

PUBLIC = "93.184.216.34"  # a documentation-range public number (example.com's)
PRIVATE = "10.0.0.7"


def resolver(answers: dict[str, list[str]]) -> Resolver:
    """A pretend DNS: each name's numbers, or not found."""

    async def lookup(host: str) -> Sequence[str]:
        if host not in answers:
            raise OSError("not found")
        return answers[host]

    return lookup


NAMES = resolver(
    {
        "shop.example.com": [PUBLIC],
        "inside.example.com": [PRIVATE],
        "mixed.example.com": [PUBLIC, PRIVATE],
        "loopback.example.com": ["127.0.0.1"],
    }
)


@pytest.mark.parametrize(
    ("url", "why"),
    [
        ("https://shop.example.com", None),
        ("https://shop.example.com/health", None),
        ("http://shop.example.com", "must be an https:// address"),
        ("https://user:pw@shop.example.com", "may not hold a user name or password"),
        ("https://shop.example.com:8443", "must use the normal https port"),
        ("https://shop.example.com:99999", "is not a usable address"),
        (f"https://{PUBLIC}", "must use the site's name, not an IP number"),
        ("https://[::1]", "must use the site's name, not an IP number"),
        ("https://localhost", "points inside a private network"),
        ("https://printer.local", "points inside a private network"),
        ("https://nas.home.arpa", "points inside a private network"),
        ("https://inside.example.com", "points inside a private network"),
        ("https://mixed.example.com", "points inside a private network"),
        ("https://loopback.example.com", "points inside a private network"),
        ("https://nowhere.example.com", "could not be found on the internet"),
        ("https://", "is not a usable address"),
    ],
)
def test_only_a_public_https_name_may_be_watched(url: str, why: str | None) -> None:
    said = asyncio.run(public_url_problem(url, NAMES))
    assert said == why
    if said is not None:
        assert url not in said  # never quotes the address


def _probe(seen: list[httpx.Request], hosts: frozenset[str], status: int = 200) -> PublicStatusProbe:
    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, text="the page is never read")

    return PublicStatusProbe(hosts, resolver=NAMES, transport=httpx.MockTransport(serve))


def test_a_check_goes_to_the_number_it_checked_with_the_name_kept_for_tls_and_host() -> None:
    seen: list[httpx.Request] = []

    async def body() -> int:
        async with _probe(seen, frozenset({"shop.example.com"}), status=301) as probe:
            assert isinstance(probe, StatusGetter)
            return (await probe.status_of("https://shop.example.com/health")).status

    assert asyncio.run(body()) == 301  # a redirect is reported, never followed
    (request,) = seen
    assert (request.method, request.url.host, request.url.path) == ("GET", PUBLIC, "/health")
    assert request.headers["host"] == "shop.example.com"
    assert request.extensions["sni_hostname"] == "shop.example.com"


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("https://inside.example.com", NetErrorCode.BLOCKED),  # its name now points inside
        ("https://mixed.example.com", NetErrorCode.BLOCKED),
        ("https://other.example.com", NetErrorCode.BLOCKED),  # not one of this connection's addresses
        ("http://shop.example.com", NetErrorCode.BLOCKED),
        ("https://shop.example.com/?q=1", NetErrorCode.BLOCKED),
    ],
)
def test_an_address_that_is_not_public_or_not_listed_is_never_asked(url: str, code: NetErrorCode) -> None:
    seen: list[httpx.Request] = []
    hosts = frozenset({"shop.example.com", "inside.example.com", "mixed.example.com"})

    async def body() -> None:
        async with _probe(seen, hosts) as probe:
            await probe.status_of(url)

    with pytest.raises(NetError) as caught:
        asyncio.run(body())
    assert caught.value.net_code is code
    assert seen == []


def test_the_status_probe_reads_no_data() -> None:
    async def body() -> None:
        async with _probe([], frozenset({"shop.example.com"})) as probe:
            await probe.get_json("/", {})

    with pytest.raises(NetError) as caught:
        asyncio.run(body())
    assert caught.value.net_code is NetErrorCode.BLOCKED
