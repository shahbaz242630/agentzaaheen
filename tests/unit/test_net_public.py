"""Only public addresses (core/net/public.py): the lookup, empty and unreadable answers, wrapped IPv6."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Sequence

import pytest

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.public import check_public, is_ip_literal, is_public, pinned_base, resolve
from tests.integration.conftest import run


def test_the_real_lookup_returns_every_address(monkeypatch: pytest.MonkeyPatch) -> None:
    async def getaddrinfo(host: str, port: int, *, type: int) -> list[tuple[object, ...]]:  # noqa: A002
        assert (host, port, type) == ("example.com", 443, socket.SOCK_STREAM)
        return [(0, 0, 0, "", ("93.184.216.34", 443)), (0, 0, 0, "", ("2606:2800:220:1::248", 443, 0, 0))]

    async def body() -> Sequence[str]:
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
        return await resolve("example.com")

    assert run(body()) == ["93.184.216.34", "2606:2800:220:1::248"]


def test_a_name_with_no_answers_is_not_found() -> None:
    async def nothing(host: str) -> Sequence[str]:
        return []

    with pytest.raises(NetError) as caught:
        run(check_public("example.com", nothing))
    assert caught.value.net_code is NetErrorCode.UNAVAILABLE


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("93.184.216.34", True),
        ("fe80::1%eth0", False),
        ("not an address", False),
        ("::ffff:93.184.216.34", True),
        ("64:ff9b::5db8:d822", False),  # NAT64 is refused even around a public IPv4
        ("::7f00:1", False),  # deprecated IPv4-compatible ::/96 around 127.0.0.1
        ("::a00:7", False),  # ... around 10.0.0.7
        ("::5db8:d822", False),  # ... refused even around a public IPv4
        ("2606:2800:220:1::248", True),  # an ordinary public IPv6 number
    ],
)
def test_is_public(address: str, public: bool) -> None:
    assert is_public(address) is public


def test_ip_literals_and_pinned_bases() -> None:
    assert is_ip_literal("[::1]")
    assert is_ip_literal("10.0.0.1")
    assert not is_ip_literal("example.com")
    assert pinned_base("93.184.216.34") == "https://93.184.216.34"
    assert pinned_base("2606:2800::1") == "https://[2606:2800::1]"
