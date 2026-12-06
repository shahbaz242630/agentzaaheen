"""Private addresses (core/net/public.py, ADR-046 slice 3): ``check_private`` and ``address_class``.

Every answer must be private (loopback, RFC 1918, CGNAT, ULA) for ``check_private``; link-local and
metadata numbers and names are never reached; a host sits wholly on one side for ``address_class``.
"""

from __future__ import annotations

from collections.abc import Coroutine, Sequence
from typing import Any

import pytest

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.public import (
    Resolver,
    address_class,
    check_private,
    is_loopback,
    is_metadata,
    is_metadata_name,
    is_private,
    pinned_url,
)
from tests.integration.conftest import run


def answers(*addresses: str) -> Resolver:
    async def resolver(host: str) -> Sequence[str]:
        return list(addresses)

    return resolver


def refused(call: Coroutine[Any, Any, object]) -> NetError:
    with pytest.raises(NetError) as caught:
        run(call)
    return caught.value


@pytest.mark.parametrize(
    ("address", "private"),
    [
        ("127.0.0.1", True),
        ("10.1.2.3", True),
        ("172.16.0.9", True),
        ("172.32.0.1", False),  # just outside 172.16/12
        ("192.168.1.10", True),
        ("100.64.0.1", True),  # CGNAT (Tailscale)
        ("100.128.0.1", False),  # just outside 100.64/10
        ("::1", True),
        ("fd12:3456::1", True),  # ULA
        ("fd00:ec2::254", False),  # AWS metadata over IPv6, inside ULA: never private
        ("169.254.169.254", False),  # metadata
        ("fe80::1%eth0", False),  # link-local
        ("::ffff:10.0.0.1", True),  # IPv4-mapped is read as the IPv4 number
        ("8.8.8.8", False),
        ("0.0.0.0", False),  # noqa: S104  # a test value, never bound
        ("64:ff9b::a00:1", False),  # NAT64 is neither side
        ("not a number", False),
    ],
)
def test_is_private(address: str, private: bool) -> None:
    assert is_private(address) is private


def test_metadata_and_loopback_numbers_and_names() -> None:
    assert is_metadata("169.254.169.254")
    assert is_metadata("fd00:ec2::254")
    assert is_metadata("::ffff:169.254.169.254")
    assert not is_metadata("10.0.0.1")
    assert not is_metadata("garbage")
    assert is_loopback("127.0.0.53")
    assert is_loopback("::1")
    assert not is_loopback("10.0.0.1")
    assert not is_loopback("garbage")
    assert is_metadata_name("metadata.google.internal")
    assert is_metadata_name("METADATA.google.internal.")
    assert is_metadata_name("metadata")
    assert not is_metadata_name("metadata.example.com")


def test_every_private_answer_passes_and_zones_are_dropped() -> None:
    found = run(check_private("ollama", answers("172.18.0.5", "fd00:1::5%eth0")))
    assert found == ["172.18.0.5", "fd00:1::5"]


def test_an_ip_number_stands_for_itself_without_a_lookup() -> None:
    async def never(host: str) -> Sequence[str]:
        raise AssertionError("an IP number is never looked up")

    assert run(check_private("192.168.1.10", never)) == ["192.168.1.10"]
    assert run(check_private("[fd00::7]", never)) == ["fd00::7"]
    error = refused(check_private("169.254.169.254", never))
    assert error.net_code is NetErrorCode.BLOCKED


def test_one_public_answer_is_refused() -> None:
    error = refused(check_private("gpu.lan", answers("10.0.0.2", "93.184.216.34")))
    assert error.net_code is NetErrorCode.BLOCKED


def test_metadata_answers_and_names_are_refused() -> None:
    assert (
        refused(check_private("sneaky", answers("10.0.0.2", "169.254.169.254"))).net_code
        is NetErrorCode.BLOCKED
    )
    assert (
        refused(check_private("metadata.google.internal", answers("10.0.0.2"))).net_code
        is NetErrorCode.BLOCKED
    )


def test_a_name_that_cannot_be_found_is_unavailable() -> None:
    async def broken(host: str) -> Sequence[str]:
        raise OSError("no such name")

    assert refused(check_private("ollama", broken)).net_code is NetErrorCode.UNAVAILABLE
    assert refused(check_private("ollama", answers())).net_code is NetErrorCode.UNAVAILABLE


def test_the_class_of_a_host_is_one_side_or_refused() -> None:
    public = run(address_class("tunnel.example.com", answers("104.16.0.1", "2606:4700::1")))
    assert public == ("public", ["104.16.0.1", "2606:4700::1"])
    assert run(address_class("gpu.lan", answers("192.168.0.4"))) == ("private", ["192.168.0.4"])
    mixed = refused(address_class("both.example.com", answers("104.16.0.1", "10.0.0.1")))
    assert mixed.net_code is NetErrorCode.BLOCKED
    odd = refused(address_class("odd.example.com", answers("0.0.0.0")))  # noqa: S104  # a test value
    assert odd.net_code is NetErrorCode.BLOCKED


def test_pinned_urls_carry_the_port() -> None:
    assert pinned_url("http", "10.0.0.1", 11434) == "http://10.0.0.1:11434"
    assert pinned_url("https", "fd00::1", 8443) == "https://[fd00::1]:8443"
