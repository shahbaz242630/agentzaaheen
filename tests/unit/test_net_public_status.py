"""Addresses a customer types in for uptime (F21): only public https names, checked again and pinned."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence

import httpx
import pytest

from agentzaaheen.core.net import NetError, NetErrorCode, PublicStatusProbe, public_url_problem
from agentzaaheen.core.net.probe import CONNECT_ATTEMPTS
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


def test_the_status_probe_reads_no_list_either() -> None:
    async def body() -> None:
        async with _probe([], frozenset({"shop.example.com"})) as probe:
            await probe.get_json_list("/", {})

    with pytest.raises(NetError) as caught:
        asyncio.run(body())
    assert caught.value.net_code is NetErrorCode.BLOCKED


SECOND = "93.184.216.35"  # another documentation-range public number
TWO = resolver({"shop.example.com": [SECOND, PUBLIC, "2606:2800:220:1:248:1893:25c8:1946"]})


def _failing(fail: Mapping[str, Exception], seen: list[str]) -> httpx.MockTransport:
    """Each number answers 200, unless ``fail`` names it: then that error is raised on connect."""

    def serve(request: httpx.Request) -> httpx.Response:
        number = request.url.host
        seen.append(number)
        if number in fail:
            raise fail[number]
        return httpx.Response(204)

    return httpx.MockTransport(serve)


def _status(transport: httpx.MockTransport) -> int:
    async def body() -> int:
        async with PublicStatusProbe(
            frozenset({"shop.example.com"}), resolver=TWO, transport=transport
        ) as probe:
            return (await probe.status_of("https://shop.example.com")).status

    return asyncio.run(body())


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ConnectTimeout("slow")])
def test_a_number_that_cannot_be_connected_to_moves_on_to_the_next(error: Exception) -> None:
    seen: list[str] = []
    assert _status(_failing({SECOND: error}, seen)) == 204
    assert seen == [SECOND, PUBLIC]  # IPv4 numbers first, in the order found; the IPv6 one never needed


def test_when_every_number_fails_to_connect_the_last_failure_is_said() -> None:
    seen: list[str] = []
    every = {
        PUBLIC: httpx.ConnectError("refused"),
        SECOND: httpx.ConnectError("refused"),
        "2606:2800:220:1:248:1893:25c8:1946": httpx.ConnectTimeout("slow"),
    }
    with pytest.raises(NetError) as caught:
        _status(_failing(every, seen))
    assert caught.value.net_code is NetErrorCode.TIMEOUT
    # One number was slow, so every number is tried again on fresh connections, IPv6 last each round.
    assert len(seen) == 3 * CONNECT_ATTEMPTS
    assert all(":" in seen[i] for i in range(2, len(seen), 3))


def test_when_every_number_refuses_they_are_tried_only_once() -> None:
    seen: list[str] = []
    every = dict.fromkeys([PUBLIC, SECOND, "2606:2800:220:1:248:1893:25c8:1946"], httpx.ConnectError("no"))
    with pytest.raises(NetError) as caught:
        _status(_failing(every, seen))
    assert caught.value.net_code is NetErrorCode.UNAVAILABLE
    assert len(seen) == 3


def test_a_slow_connect_to_the_only_number_is_tried_again() -> None:
    seen: list[str] = []
    calls = {"n": 0}

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectTimeout("lost")
        return httpx.Response(204)

    async def body() -> int:
        async with PublicStatusProbe(
            frozenset({"shop.example.com"}), resolver=NAMES, transport=httpx.MockTransport(serve)
        ) as probe:
            return (await probe.status_of("https://shop.example.com")).status

    assert asyncio.run(body()) == 204
    assert seen == [PUBLIC, PUBLIC]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ReadTimeout("no answer"), NetErrorCode.TIMEOUT),
        (httpx.RemoteProtocolError("garbled"), NetErrorCode.UNAVAILABLE),
    ],
)
def test_a_failure_after_the_request_was_sent_is_not_retried_on_another_number(
    error: Exception, code: NetErrorCode
) -> None:
    seen: list[str] = []
    first = sorted([PUBLIC, SECOND])  # whichever IPv4 number is tried first fails after sending
    with pytest.raises(NetError) as caught:
        _status(_failing(dict.fromkeys(first, error), seen))
    assert caught.value.net_code is code
    assert len(seen) == 1  # something was sent: never sent again elsewhere


def test_a_name_that_takes_too_long_to_look_up_is_a_timeout_and_nothing_is_asked() -> None:
    seen: list[str] = []

    async def slow(host: str) -> Sequence[str]:
        await asyncio.sleep(5)
        return [PUBLIC]

    async def body() -> int:
        async with PublicStatusProbe(
            frozenset({"shop.example.com"}), resolver=slow, timeout_s=0.05, transport=_failing({}, seen)
        ) as probe:
            return (await probe.status_of("https://shop.example.com")).status

    with pytest.raises(NetError) as caught:
        asyncio.run(body())
    assert caught.value.net_code is NetErrorCode.TIMEOUT
    assert seen == []


@pytest.mark.parametrize("answer_s", [0.07, 4.0])
def test_only_the_lookup_and_the_try_that_answered_are_timed(
    answer_s: float, capsys: pytest.CaptureFixture[str]
) -> None:
    now = [100.0]
    seen: list[str] = []

    async def lookup(_host: str) -> Sequence[str]:
        now[0] += 0.01
        return [PUBLIC, SECOND]

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if len(seen) <= 2:  # the first number, then the second, lose their packets
            now[0] += 2.5
            raise httpx.ConnectTimeout("lost")
        now[0] += answer_s
        return httpx.Response(200)

    async def body() -> int:
        async with PublicStatusProbe(
            frozenset({"shop.example.com"}),
            resolver=lookup,
            transport=httpx.MockTransport(serve),
            clock=lambda: now[0],
        ) as probe:
            return (await probe.status_of("https://shop.example.com")).elapsed_ms

    assert asyncio.run(body()) == round((0.01 + answer_s) * 1000)
    assert seen == [PUBLIC, SECOND, PUBLIC]
    assert "on connect try 3" in capsys.readouterr().err
