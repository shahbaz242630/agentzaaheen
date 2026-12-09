"""The laptop's side of the model map's levels (tools/dashboard_models.py, ADR-046 slice 6).

- A level's call goes through the OpenAI door for any OpenAI-compatible host (and ``api.openai.com``),
  to the pinned number, with the key the row names opened for that call; the Anthropic kind is the one
  Claude door. Without the laptop database a host that names a slot is refused before anything is sent.
- :func:`level_hosts` reads the laptop tenant's rows at each ask.

No real network and no real database.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest

from agentzaaheen.core.net import ClaudeClient, NetError, NetErrorCode, OpenAIDoor
from agentzaaheen.core.policy import ModelRoutes
from agentzaaheen.core.policy.model_host_control import slot_ref
from agentzaaheen.core.policy.model_routes import RowLevels, host_from_row
from agentzaaheen.core.sdk import ModelLevel
from tests.unit.test_dashboard_model_hosts import NOW, _added, run
from tests.unit.test_model_routes import FAKE_OWN_KEY, Switches
from tools.dashboard_models import door_opener, host_door, level_hosts

DOOR = UUID("00000000-0000-4000-8000-00000000d001")
OPENAI_ROW = _added(
    host_id=DOOR,
    label="gpt",
    kind="openai_cloud",
    base_url="https://api.openai.com",
    upstream_model="gpt-model",
    uses=frozenset({"chat"}),
    trust="cloud",
    auth="bearer",
    key_ref=slot_ref(DOOR, "api_key"),
    access_ref=None,
    price_in_usd=Decimal("0.15"),
    price_out_usd=Decimal("0.6"),
)
ANSWER = {
    "choices": [{"message": {"content": "done"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 2},
}


async def public(host: str) -> Sequence[str]:
    return ["104.16.0.1"]


def test_the_openai_door_is_opened_with_the_rows_own_key_to_the_pinned_number() -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ANSWER)

    switches = Switches()
    host = host_from_row(OPENAI_ROW)
    opened = door_opener(switches, transport=httpx.MockTransport(server), resolver=public)(host)
    assert isinstance(opened, OpenAIDoor)

    async def body() -> str:
        async with opened as door:
            reply = await door.message(
                model="gpt-model", system=[], messages=[{"role": "user", "content": "x"}], max_tokens=5
            )
            return reply.text

    assert run(body()) == "done"
    [request] = seen
    assert request.headers["Authorization"] == f"Bearer {FAKE_OWN_KEY}"
    assert request.headers["Host"] == "api.openai.com"
    assert json.loads(request.content)["max_completion_tokens"] == 5
    assert switches.opened == [f"api_key:{DOOR}"]


def test_without_the_database_a_host_that_names_a_slot_is_refused_before_sending() -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ANSWER)

    opened = host_door(host_from_row(_added()), None, transport=httpx.MockTransport(server), resolver=public)

    async def body() -> None:
        async with opened as door:
            await door.message(model="qwen3:8b", system=[], messages=[], max_tokens=5)

    with pytest.raises(NetError) as caught:
        asyncio.run(body())
    assert caught.value.net_code is NetErrorCode.AUTH
    assert seen == []


def test_a_lan_host_without_a_key_needs_no_slots() -> None:
    lan_row = _added(base_url="http://ollama:11434", auth="none", key_ref=None, access_ref=None)
    opened = host_door(host_from_row(lan_row), None, transport=None)
    assert isinstance(opened, OpenAIDoor)
    assert opened.host == "ollama"


def test_the_anthropic_kind_is_the_one_claude_door_for_its_own_model() -> None:
    claude_row = replace(
        OPENAI_ROW, kind="anthropic", base_url="https://api.anthropic.com", upstream_model="claude-sonnet-5-5"
    )
    opened = host_door(host_from_row(claude_row), Switches(), transport=None)
    assert isinstance(opened, ClaudeClient)
    unsaved = host_door(host_from_row(replace(claude_row, key_ref=None)), None, transport=None)
    assert isinstance(unsaved, ClaudeClient)  # its key slot stops the call as net.auth


def test_level_hosts_reads_the_laptop_tenants_rows_at_each_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[object] = []

    class Laptop:
        async def database(self) -> str:
            return "db"

    async def fake_read(db: object, tenant: UUID) -> ModelRoutes:
        reads.append(db)
        return ModelRoutes({"level3": host_from_row(OPENAI_ROW)}, "rows")

    monkeypatch.setattr("tools.dashboard_models.read_routes", fake_read)
    levels: Any = level_hosts(Laptop(), clock=lambda: NOW, transport=None)  # type: ignore[arg-type]
    assert isinstance(levels, RowLevels)
    found = run(levels.hosted(ModelLevel.SONNET))
    assert found is not None
    assert found.entry.model_id == "gpt"
    assert found.entry.cloud
    assert run(levels.hosted(ModelLevel.OPUS)) is None
    assert reads == ["db", "db"]
