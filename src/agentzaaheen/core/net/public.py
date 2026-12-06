"""Only public addresses: the checks every call to an address someone else chose goes through.

Used by the custom MCP calls (ADR-SEC-011), the web page reader (ADR-SEC-013) and
the addresses a customer gives a connection with no key (uptime, F21).
A name is looked up once; every answer must be a public (global) IP number, or
the call is refused before a byte leaves, so a name can never be used to reach
inside this machine or its network. The caller then connects to that exact
number (**pinned**), keeping the name for TLS and the Host header, so the name
cannot change its answer between the check and the connection (DNS rebinding).

:func:`check_private` is its sibling for a customer's own model host on their
own network (ADR-046): every answer must be loopback, RFC 1918, CGNAT or IPv6
ULA, and never a link-local or cloud metadata address. :func:`address_class`
says which side a host is on, so a caller can check it stays there.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal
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


# ---------------------------------------------------------------- private addresses (ADR-046 slice 3)

# Cloud metadata services: never reached, whatever class a host is in. A name is compared exactly.
METADATA_NAMES = frozenset({"metadata.google.internal", "metadata.goog", "metadata"})
_METADATA_NETS = tuple(
    ipaddress.ip_network(net) for net in ("169.254.0.0/16", "fe80::/10", "fd00:ec2::254/128")
)
# Private ranges a customer's own model host may sit in: loopback, RFC 1918, CGNAT (Tailscale) and ULA.
_PRIVATE_NETS = tuple(
    ipaddress.ip_network(net)
    for net in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
    )
)
_LOOPBACK_NETS = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"))


def _number(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The IP number in ``address`` (an IPv4-mapped IPv6 number unwrapped), or ``None``."""
    try:
        number = ipaddress.ip_address(address.split("%", maxsplit=1)[0])
    except ValueError:
        return None
    if isinstance(number, ipaddress.IPv6Address) and number.ipv4_mapped is not None:
        return number.ipv4_mapped
    return number


def is_metadata(address: str) -> bool:
    """Whether ``address`` is link-local or a cloud metadata number (never reached by anything)."""
    number = _number(address)
    return number is not None and any(number in net for net in _METADATA_NETS)


def is_private(address: str) -> bool:
    """Whether ``address`` is loopback, RFC 1918, CGNAT 100.64/10 or IPv6 ULA, and not a metadata number."""
    number = _number(address)
    if number is None or is_metadata(address):
        return False
    return any(number in net for net in _PRIVATE_NETS)


def is_loopback(address: str) -> bool:
    """Whether ``address`` is a loopback number (``127.0.0.0/8`` or ``::1``)."""
    number = _number(address)
    return number is not None and any(number in net for net in _LOOPBACK_NETS)


def is_metadata_name(host: str) -> bool:
    """Whether ``host`` names a cloud metadata service (an exact name, case and final dot ignored)."""
    return host.lower().rstrip(".") in METADATA_NAMES


async def _answers(host: str, resolver: Resolver) -> list[str]:
    """Every address of ``host`` (an IP number stands for itself); refused if it names a metadata service."""
    if is_metadata_name(host):
        raise NetError(NetErrorCode.BLOCKED, "the name is a cloud metadata service")
    if is_ip_literal(host):
        addresses = [host.strip("[]")]
    else:
        try:
            addresses = [address.split("%")[0] for address in await resolver(host)]
        except (OSError, UnicodeError):
            raise NetError(NetErrorCode.UNAVAILABLE, "the name could not be found") from None
    if not addresses:
        raise NetError(NetErrorCode.UNAVAILABLE, "the name could not be found")
    if any(is_metadata(address) for address in addresses):
        raise NetError(NetErrorCode.BLOCKED, "the name points at a link-local or metadata address")
    return addresses


async def check_private(host: str, resolver: Resolver) -> list[str]:
    """Every address of ``host``, if all are private (loopback, RFC 1918, CGNAT, ULA); refused otherwise.

    The sibling of :func:`check_public` for a customer's own model host on their own network (a
    single-label compose name such as ``ollama`` included: the same "every answer is private" rule
    applies). Link-local and metadata addresses and names are never private.
    """
    addresses = await _answers(host, resolver)
    if not all(is_private(address) for address in addresses):
        raise NetError(NetErrorCode.BLOCKED, "the name points outside the private network")
    return addresses


AddressClass = Literal["public", "private"]  # which side of the network every answer is on


async def address_class(host: str, resolver: Resolver) -> tuple[AddressClass, list[str]]:
    """Whether every address of ``host`` is public or every one private, and the addresses; else refused.

    A name whose answers are mixed, or include a metadata, link-local or other special number, is
    refused: a host must sit wholly on one side, and the caller checks it stays there on every call.
    """
    addresses = await _answers(host, resolver)
    if all(is_public(address) for address in addresses):
        return "public", addresses
    if all(is_private(address) for address in addresses):
        return "private", addresses
    raise NetError(NetErrorCode.BLOCKED, "the name points at addresses of more than one kind")


def pinned_url(scheme: str, number: str, port: int) -> str:
    """``<scheme>://<number>:<port>`` for one checked IP number (IPv6 in brackets)."""
    return f"{scheme}://[{number}]:{port}" if ":" in number else f"{scheme}://{number}:{port}"
