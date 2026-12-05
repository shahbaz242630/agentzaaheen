"""Only public addresses: the checks every call to an address someone else chose goes through.

Used by the custom MCP calls (ADR-SEC-011), the web page reader (ADR-SEC-013) and
the addresses a customer gives a connection with no key (uptime, F21).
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
from urllib.parse import urlsplit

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


# IPv6 ranges that carry an IPv4 number inside (NAT64, 6to4, Teredo, and the deprecated IPv4-compatible
# ::/96 such as ::7f00:1): a gateway or an old stack may reach a private one.
_WRAPPING = tuple(
    ipaddress.ip_network(net) for net in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32", "::/96")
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


async def public_url_problem(url: str, resolver: Resolver = resolve) -> str | None:  # noqa: PLR0911
    """Why ``url`` may not be fetched as a public address, in plain words (never quoting it); else ``None``.

    For an address a customer typed into a connection's settings (uptime, F21): https on the
    normal port, no user or password, a name (never an IP number) that is not a local one, and
    every address the name points to must be public. The check is made again, and the number
    pinned, before each fetch (``core.net.probe.PublicStatusProbe``), so a name that changes its
    answer later is still refused.
    """
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return "is not a usable address"
    if parts.scheme != "https":
        return "must be an https:// address"
    if parts.username is not None or parts.password is not None:
        return "may not hold a user name or password"
    if port not in (None, 443):
        return "must use the normal https port"
    host = parts.hostname or ""
    if not host:
        return "is not a usable address"
    if is_ip_literal(host):
        return "must use the site's name, not an IP number"
    if "." not in host or host.endswith(LOCAL_SUFFIXES):
        return "points inside a private network"
    try:
        await check_public(host, resolver)
    except NetError as exc:
        if exc.net_code is NetErrorCode.BLOCKED:
            return "points inside a private network"
        return "could not be found on the internet"
    return None


def pinned_base(number: str) -> str:
    """``https://<number>`` for one checked IP number (IPv6 in brackets)."""
    return f"https://[{number}]" if ":" in number else f"https://{number}"
