"""This machine, seen from inside the bundle's container: ``host.docker.internal`` (ADR-SEC-018 §6).

The bundle's app runs in Docker, where ``127.0.0.1`` is the container itself.
A model server or SearXNG running natively on the same machine (outside the
bundle) is reached at ``host.docker.internal`` instead. A model key may go
there over plain http, but only when that name means the very machine the
container runs on:

- the host name is exactly :data:`HOST_GATEWAY_NAME`;
- the app runs in a container (Docker's ``/.dockerenv`` or Podman's
  ``/run/.containerenv`` is there), so the default route is the container's
  own bridge and not a router on the network;
- the container has exactly one default-route gateway, read from
  ``/proc/net/route`` (:func:`default_gateway`), and it is a private number;
- every address the name resolves to equals that gateway (:func:`is_this_machine`).

Where no gateway is known (Windows, macOS, a program not in a container, a
route table that cannot be read or has two default routes) the answer is
"not this machine", and a key stays refused. Docker Desktop's own
``host.docker.internal`` points at the desktop's host, not the container's
gateway inside Desktop's virtual machine, so a Mac or Windows install with a
key stays refused too (ADR-047 slice 7 decides that case).

Everything here is pure except :func:`this_machine`, which reads two files; the
callers take a :data:`GatewaySource` so tests hand in their own.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Iterable
from pathlib import Path

HOST_GATEWAY_NAME = "host.docker.internal"
ROUTE_TABLE = Path("/proc/net/route")
CONTAINER_MARKS = (Path("/.dockerenv"), Path("/run/.containerenv"))
_RTF_UP = 0x1
_RTF_GATEWAY = 0x2
_ANY = "00000000"  # a default route's destination and mask

GatewaySource = Callable[[], str | None]


def default_gateway(table: str) -> str | None:
    """The one default-route gateway in a ``/proc/net/route`` text, as a dotted number; else ``None``.

    ``None`` when there is no default route, when two default routes name different gateways (which
    machine is "this" one is then not clear), when the gateway is ``0.0.0.0``, or when the text does
    not look like a route table. The kernel writes each number as 8 hex digits in the machine's own
    byte order; little-endian is assumed (x86 and ARM), and a big-endian machine reads a different
    number, which never matches, so a key is refused there rather than sent.
    """
    lines = table.splitlines()
    if not lines:
        return None
    header = lines[0].split()
    try:
        destination, gateway, flags, mask = (
            header.index(name) for name in ("Destination", "Gateway", "Flags", "Mask")
        )
    except ValueError:
        return None
    found: set[str] = set()
    for line in lines[1:]:
        fields = line.split()
        if len(fields) < len(header):
            continue
        try:
            flag = int(fields[flags], 16)
            number = int(fields[gateway], 16)
        except ValueError:
            continue
        if fields[destination] != _ANY or fields[mask] != _ANY:
            continue
        if flag & (_RTF_UP | _RTF_GATEWAY) != _RTF_UP | _RTF_GATEWAY or not 0 < number <= 0xFFFFFFFF:
            continue
        found.add(str(ipaddress.IPv4Address(number.to_bytes(4, "little"))))
    if len(found) != 1:
        return None
    (only,) = found
    return only if ipaddress.IPv4Address(only).is_private else None


def this_machine(table: Path = ROUTE_TABLE, marks: Iterable[Path] = CONTAINER_MARKS) -> str | None:
    """This container's default-route gateway (the machine it runs on), or ``None`` outside a container."""
    if not any(mark.exists() for mark in marks):
        return None
    try:
        text = table.read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    return default_gateway(text)


def is_this_machine(numbers: Iterable[str], gateway: str | None) -> bool:
    """Whether every one of ``numbers`` (at least one) is exactly ``gateway``; never with no gateway."""
    if gateway is None:
        return False
    try:
        wanted = ipaddress.ip_address(gateway)
        found = [ipaddress.ip_address(number) for number in numbers]
    except ValueError:
        return False
    return bool(found) and all(number == wanted for number in found)
