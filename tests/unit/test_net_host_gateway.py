"""This machine from inside the bundle's container: ``host.docker.internal`` (ADR-SEC-018 §6).

- The default-route gateway is read from a ``/proc/net/route`` text: exactly one default route, up,
  with a gateway, private; anything else (none, two different ones, junk) is "not known".
- Outside a container (no ``/.dockerenv`` or ``/run/.containerenv``) nothing is known, whatever the
  route table says: a bare host's default route is a router on the network, never "this machine".
- A name is this machine only when every address it resolves to is exactly that gateway.

Addresses are documentation or Docker-default ranges only.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from agentzaaheen.core.net.host_gateway import default_gateway, is_this_machine, this_machine

ANY = "0.0.0.0"  # noqa: S104  # a route table's "any" (default route), never a bind address
HEADER = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT"


def hexed(number: str) -> str:
    """A dotted IPv4 number as the kernel writes it in /proc/net/route (little-endian hex)."""
    return f"{int.from_bytes(ipaddress.IPv4Address(number).packed, 'little'):08X}"


def route(destination: str, gateway: str, flags: int, mask: str, iface: str = "eth0") -> str:
    return f"{iface}\t{hexed(destination)}\t{hexed(gateway)}\t{flags:04X}\t0\t0\t0\t{hexed(mask)}\t0\t0\t0"


def table(*rows: str) -> str:
    return "\n".join((HEADER, *rows)) + "\n"


BRIDGE = route("172.18.0.0", ANY, 0x1, "255.255.0.0")  # the container's own subnet, no gateway
DEFAULT = route(ANY, "172.18.0.1", 0x3, ANY)  # up + gateway


def test_reads_the_one_default_route_gateway() -> None:
    assert default_gateway(table(DEFAULT, BRIDGE)) == "172.18.0.1"
    assert default_gateway(table(BRIDGE, DEFAULT)) == "172.18.0.1"
    # the same gateway twice (two default routes through the same bridge) is still one machine
    assert default_gateway(table(DEFAULT, route(ANY, "172.18.0.1", 0x3, ANY, "eth1"))) == ("172.18.0.1")


def test_nothing_is_known_when_the_table_does_not_say_one_machine() -> None:
    assert default_gateway("") is None
    assert default_gateway(table()) is None
    assert default_gateway(table(BRIDGE)) is None  # no default route
    assert default_gateway("not a route table\n1 2 3\n") is None
    two = route(ANY, "172.19.0.1", 0x3, ANY, "eth1")
    assert default_gateway(table(DEFAULT, two)) is None  # two different machines: refuse
    down = route(ANY, "172.18.0.1", 0x2, ANY)  # not up
    assert default_gateway(table(down)) is None
    direct = route(ANY, "172.18.0.1", 0x1, ANY)  # up, but no gateway flag
    assert default_gateway(table(direct)) is None
    assert default_gateway(table(route(ANY, ANY, 0x3, ANY))) is None
    assert default_gateway(table(route(ANY, "8.8.8.8", 0x3, ANY))) is None  # public: never
    narrow = route(ANY, "172.18.0.1", 0x3, "255.0.0.0")  # destination 0 but not the default mask
    assert default_gateway(table(narrow)) is None
    assert default_gateway(table("eth0\t00000000\tZZZZ\t0003\t0\t0\t0\t00000000\t0\t0\t0")) is None
    assert default_gateway(table("eth0\t00000000")) is None  # a cut-off line


@given(st.ip_addresses(v=4).filter(lambda a: a.is_private and int(a) != 0))
def test_any_private_gateway_reads_back_exactly(gateway: ipaddress.IPv4Address) -> None:
    text = table(route(ANY, str(gateway), 0x3, ANY), BRIDGE)
    assert default_gateway(text) == str(gateway)


@given(st.text(max_size=400))
def test_any_text_gives_a_private_number_or_nothing(text: str) -> None:
    found = default_gateway(text)
    assert found is None or ipaddress.IPv4Address(found).is_private


def test_only_inside_a_container(tmp_path: Path) -> None:
    routes = tmp_path / "route"
    routes.write_text(table(DEFAULT, BRIDGE), encoding="ascii")
    mark = tmp_path / ".dockerenv"
    assert this_machine(routes, (mark,)) is None  # not in a container: a bare host's route is a router
    mark.touch()
    assert this_machine(routes, (mark,)) == "172.18.0.1"
    assert this_machine(tmp_path / "missing", (mark,)) is None  # Windows, macOS: no route table


def test_a_name_is_this_machine_only_when_every_address_is_the_gateway() -> None:
    assert is_this_machine(["172.18.0.1"], "172.18.0.1")
    assert is_this_machine(["172.18.0.1", "172.18.0.1"], "172.18.0.1")
    assert not is_this_machine(["172.18.0.1"], None)  # no gateway known
    assert not is_this_machine([], "172.18.0.1")  # no answer at all
    assert not is_this_machine(["172.17.0.1"], "172.18.0.1")  # Docker's default bridge, not this route
    assert not is_this_machine(["172.18.0.1", "192.0.2.10"], "172.18.0.1")  # one elsewhere: refuse
    assert not is_this_machine(["not-a-number"], "172.18.0.1")
    assert not is_this_machine(["172.18.0.1"], "not-a-number")


@given(st.lists(st.ip_addresses(), min_size=1, max_size=4), st.ip_addresses(v=4))
def test_this_machine_means_every_address_equals_the_gateway(
    numbers: list[ipaddress.IPv4Address | ipaddress.IPv6Address], gateway: ipaddress.IPv4Address
) -> None:
    found = is_this_machine([str(n) for n in numbers], str(gateway))
    assert found == all(n == gateway for n in numbers)
