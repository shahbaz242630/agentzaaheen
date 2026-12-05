"""Connecting uptime (F21): no key, only public https addresses, read through the status probe; its card."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import timedelta

import httpx
import pytest

from agentzaaheen.core.api.live import build_card
from agentzaaheen.core.api.uptime import uptime_card
from agentzaaheen.core.net import JsonClient, NetPolicy, PublicStatusProbe
from agentzaaheen.core.sdk import Expect, ProbeVerdict, SourceError, UptimeReport
from agentzaaheen.plugins.connectors.uptime.connect import CONNECTABLE, RECIPE, rules_of
from tests.fixtures import connect_answers as answers
from tests.fixtures.stripe_world import NOW

SPEC = answers.connect_spec("uptime")
SETTINGS = {"addresses": ("https://shop.example.com", "https://shop.example.com/sign-in"),
            "api_addresses": ("https://api.example.com/v1",)}  # fmt: skip


async def _public(host: str) -> Sequence[str]:
    return ["93.184.216.34"]


def test_the_manifest_asks_for_addresses_and_no_key() -> None:
    assert CONNECTABLE.source == "uptime"
    assert SPEC.keyless
    assert SPEC.cards == (RECIPE.card_id,) == ("uptime",)
    assert SPEC.reread == timedelta(minutes=5)
    assert (SPEC.key_label, SPEC.expiry, SPEC.required_read_permissions) == (None, None, ())
    assert all(setting.public for setting in SPEC.settings)
    assert SPEC.setting_problem("addresses", "https://shop.example.com") is None
    for wrong in ("http://shop.example.com", "https://Shop.Example.com", "ftp://shop.example.com"):
        assert SPEC.setting_problem("addresses", wrong) is not None


def test_each_address_gets_its_rule() -> None:
    rules = rules_of(SETTINGS)
    assert [(rule.url, rule.expect) for rule in rules] == [
        ("https://shop.example.com", Expect.OK),
        ("https://shop.example.com/sign-in", Expect.OK),
        ("https://api.example.com/v1", Expect.ANSWER),
    ]
    assert rules_of({}) == ()


def test_the_reader_asks_each_address_and_fills_the_uptime_card() -> None:
    seen: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(404 if request.headers["host"] == "api.example.com" else 200)

    async def read() -> UptimeReport:
        hosts = frozenset({"shop.example.com", "api.example.com"})
        async with PublicStatusProbe(hosts, resolver=_public, transport=httpx.MockTransport(serve)) as http:
            batch = await CONNECTABLE.reader(http, SETTINGS, NOW)
        assert isinstance(batch, UptimeReport)
        return batch

    batch = asyncio.run(read())
    assert [(site.url, site.up) for site in batch.sites] == [
        ("https://shop.example.com", True),
        ("https://shop.example.com/sign-in", True),
        ("https://api.example.com/v1", True),  # an API's 404 is an answer
    ]
    assert {r.method for r in seen} == {"GET"}
    later = NOW + timedelta(minutes=2)
    live = build_card(CONNECTABLE.card(batch), batch, read_at=NOW, schedule=SPEC.reread, now=later)
    shown = uptime_card(batch, schedule=SPEC.reread, now=later)
    assert live == shown.model_copy(update={"source": RECIPE.source_label})
    assert (live.id, live.title) == ("uptime", "Uptime")


def test_the_reader_refuses_a_client_that_is_not_a_status_probe() -> None:
    async def read() -> None:
        async with JsonClient(
            "https://shop.example.com", policy=NetPolicy(allowed_hosts=frozenset({"shop.example.com"}))
        ) as http:
            await CONNECTABLE.reader(http, SETTINGS, NOW)

    with pytest.raises(SourceError):
        asyncio.run(read())


def test_it_never_probes_a_key() -> None:
    read = asyncio.run(CONNECTABLE.read_probe(None, {}))  # type: ignore[arg-type]  # never called for real
    write = asyncio.run(CONNECTABLE.write_probe(None, {}))  # type: ignore[arg-type]
    assert (read.verdict, read.code) == (ProbeVerdict.UNEXPECTED, "connect.keyless")
    assert (write.verdict, write.code) == (ProbeVerdict.UNEXPECTED, "connect.keyless")


def test_the_card_takes_an_uptime_report_only() -> None:
    with pytest.raises(TypeError):
        CONNECTABLE.card(object())  # type: ignore[arg-type]  # the wrong kind on purpose
