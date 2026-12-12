"""The agents' phone alert (Agents tab, 12 Dec 2026): one ntfy push, held in standby, failures logged."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable

import httpx
from pydantic import SecretStr

from tools.dashboard_ask import ntfy_phone

TOPIC = SecretStr("abcdefghijklmnop" + "qrstuvwx")  # a made-up topic, 24 characters


def run(call: Awaitable[None]) -> None:
    async def wait() -> None:
        await call

    asyncio.run(wait())


def test_an_alert_is_one_push_and_standby_holds_it() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.content.decode())
        return httpx.Response(200)

    transport = httpx.MockTransport(handler)
    run(ntfy_phone(TOPIC, transport=transport)("Research finished a task", "In Eva."))
    run(ntfy_phone(TOPIC, transport=transport, may_send=lambda: False)("Held", "In Eva."))
    assert sent == ["In Eva."]


def test_a_failed_push_is_logged_never_raised() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    run(ntfy_phone(TOPIC, transport=transport)("Research finished a task", "In Eva."))
