"""Only public addresses: the checks every call to an address someone else chose goes through.

Used by the custom MCP calls (ADR-SEC-011) and the web page reader (ADR-SEC-013).
A name is looked up once; every answer must be a public (global) IP number, or
the call is refused before a byte leaves, so a name can never be used to reach
inside this machine or its network. The caller then connects to that exact
number (**pinned**), keeping the name for TLS and the Host header, so the name
cannot change its answer between the check and the connection (DNS rebinding).
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence

from agentzaaheen.core.net.errors import NetError, NetErrorCode

# Names that are never public, whatever they resolve to.
LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home.arpa", ".intranet", ".corp")

Resolver = Callable[[str], Awaitable[Sequence[str]]]


async def resolve(host: str) -> Sequence[str]:
    """Every address ``host`` resolves to (the real resolver; tests pass their own)."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def check_public(host: str, resolver: Resolver) -> list[str]:
    """Every address of ``host``, if all are public; refused otherwise."""
    try:
        addresses = await resolver(host)
    except (OSError, UnicodeError):
        raise NetError(NetErrorCode.UNAVAILABLE, "the name could not be found") from None
    if not addresses:
        raise NetError(NetErrorCode.UNAVAILABLE, "the name could not be found")
    for address in addresses:
        if not is_public(address):
            raise NetError(NetErrorCode.BLOCKED, "the name points inside a private network")
    return [address.split("%")[0] for address in addresses]


# IPv6 ranges that carry an IPv4 number inside (NAT64, 6to4, Teredo): a gateway may reach a private one.
_WRAPPING = tuple(
    ipaddress.ip_network(net) for net in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")
)


def is_public(address: str) -> bool:
    """Whether ``address`` is a public IP number, and no IPv4 number wrapped inside it is private."""
    try:
        number = ipaddress.ip_address(address.split("%", maxsplit=1)[0])
    except ValueError:
        return False
    if isinstance(number, ipaddress.IPv6Address):
        if number.ipv4_mapped is not None:
            return number.ipv4_mapped.is_global
        if any(number in net for net in _WRAPPING):
            return False
    return number.is_global


def is_ip_literal(host: str) -> bool:
    """Whether ``host`` is an IP number rather than a name."""
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def pinned_base(number: str) -> str:
    """``https://<number>`` for one checked IP number (IPv6 in brackets)."""
    return f"https://[{number}]" if ":" in number else f"https://{number}"
