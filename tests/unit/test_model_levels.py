"""Which host does each level, read at each ask (ADR-046 slice 6), and what the gateway weighs for it.

Pure rules and a faked row reader: level 2 is ``level2``, 3 is ``level3``, 4 is ``level4``; a level is
done only by a live host assigned to it, used for chat, whose last test passed; ``cloud`` is the
opposite of ``data_allowed`` at that moment (fails closed); the price is the owner's, or the pinned
Claude price for the Anthropic door on a pinned Claude id; rows that cannot be read are no host.
"""

from __future__ import annotations

import asyncio
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from hypothesis import given
from hypothesis import strategies as st

from agentzaaheen.core.llm_gateway import MODELS, ClaudeDoor, Price
from agentzaaheen.core.policy.model_routes import (
    LEVEL_JOBS,
    PASSED,
    STALE_AFTER,
    LevelHost,
    ModelHost,
    ModelRoutes,
    RowLevels,
    host_price,
    level_entry,
)
from agentzaaheen.core.sdk import ModelLevel, install_log_sink
from agentzaaheen.core.store import StoreError, StoreErrorCode

NOW = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
HOST = ModelHost(
    label="office-gpu",
    kind="openai_compatible",
    base_url="http://gpu.example.lan:8000",
    upstream_model="qwen3:8b",
    trust="private",
    uses=frozenset({"chat"}),
    verdict=PASSED,
    tested_at=NOW - timedelta(hours=1),
    host_id=uuid4(),
)
CLOUD = replace(
    HOST,
    label="gpt",
    kind="openai_cloud",
    base_url="https://api.openai.com",
    upstream_model="gpt-model",
    trust="cloud",
    host_id=uuid4(),
    price_in_usd=Decimal("0.15"),
    price_out_usd=Decimal("0.6"),
)


def _never_opened(host: ModelHost) -> AbstractAsyncContextManager[ClaudeDoor]:
    raise AssertionError("not opened in these tests")


def levels(routes: ModelRoutes | Exception | None, clock_at: datetime = NOW) -> RowLevels:
    async def read() -> ModelRoutes | None:
        if isinstance(routes, Exception):
            raise routes
        return routes

    return RowLevels(read, _never_opened, clock=lambda: clock_at)


def hosted(rows: RowLevels, level: ModelLevel) -> LevelHost | None:
    return asyncio.run(rows.hosted(level))


def test_each_level_has_its_own_job() -> None:
    assert LEVEL_JOBS == {ModelLevel.LOCAL: "level2", ModelLevel.SONNET: "level3", ModelLevel.OPUS: "level4"}


def test_a_level_is_done_by_its_own_host_only() -> None:
    rows = levels(ModelRoutes({"level3": CLOUD, "level2": HOST}, "rows"))
    found = hosted(rows, ModelLevel.SONNET)
    assert found is not None
    assert (found.host, found.entry.model_id, found.entry.level, found.entry.cloud) == (
        CLOUD,
        "gpt",
        ModelLevel.SONNET,
        True,
    )
    assert found.entry.price == Price.owner(Decimal("0.15"), Decimal("0.6"))
    assert hosted(rows, ModelLevel.OPUS) is None  # level 4 has no host: never level 3's
    assert hosted(rows, ModelLevel.DECIDER) is None
    assert hosted(rows, ModelLevel.CODE) is None
    local = hosted(rows, ModelLevel.LOCAL)
    assert local is not None
    assert local.entry.cloud is False
    assert local.entry.price is None


def test_no_rows_a_host_not_for_chat_or_not_passed_is_no_host() -> None:
    assert hosted(levels(None), ModelLevel.SONNET) is None
    embed_only = replace(HOST, uses=frozenset({"embed"}))
    failed = replace(HOST, verdict="model_host.refused_auth")
    untested = replace(HOST, verdict=None, tested_at=None)
    search = replace(HOST, kind="searxng", uses=frozenset({"chat"}))
    for host in (embed_only, failed, untested, search):
        assert hosted(levels(ModelRoutes({"level3": host}, "rows")), ModelLevel.SONNET) is None


def test_rows_that_cannot_be_read_are_no_host_and_said() -> None:
    said: list[dict[str, object]] = []
    install_log_sink(lambda line: said.append(dict(line)))
    try:
        assert hosted(levels(StoreError(StoreErrorCode.UNAVAILABLE, "down")), ModelLevel.SONNET) is None
    finally:
        install_log_sink(None)
    assert [line["event"] for line in said] == ["model_level_unreadable"]


def test_the_door_is_opened_for_the_host_itself() -> None:
    opened: list[ModelHost] = []

    def opener(host: ModelHost) -> Any:
        opened.append(host)
        return "a door"

    async def read() -> ModelRoutes:
        return ModelRoutes({"level4": CLOUD}, "rows")

    found = asyncio.run(RowLevels(read, opener, clock=lambda: NOW).hosted(ModelLevel.OPUS))
    assert found is not None
    door: object = found.door()
    assert door == "a door"
    assert opened == [CLOUD]


@given(age_hours=st.integers(min_value=0, max_value=24 * 30))
def test_a_private_host_is_free_only_while_its_test_is_fresh(age_hours: int) -> None:
    host = replace(HOST, tested_at=NOW - timedelta(hours=age_hours))
    found = level_entry(host, ModelLevel.SONNET, now=NOW)
    fresh = timedelta(hours=age_hours) <= STALE_AFTER
    assert found.cloud is not fresh
    assert found.price is None  # no owner price: free when private, refused by the gateway when cloud


def test_a_private_host_with_a_price_is_free_while_private_and_priced_once_not() -> None:
    priced = replace(HOST, price_in_usd=Decimal(1), price_out_usd=Decimal(2))
    assert level_entry(priced, ModelLevel.SONNET, now=NOW).price is None
    stale = level_entry(priced, ModelLevel.SONNET, now=NOW + timedelta(days=8))
    assert (stale.cloud, stale.price) == (True, Price.owner(Decimal(1), Decimal(2)))


def test_cloud_doors_and_cloud_hosts_are_always_cloud() -> None:
    assert level_entry(CLOUD, ModelLevel.OPUS, now=NOW).cloud
    assert level_entry(replace(HOST, trust="cloud"), ModelLevel.OPUS, now=NOW).cloud


def test_the_anthropic_door_uses_the_pinned_claude_price_when_no_price_was_typed() -> None:
    sonnet = MODELS[ModelLevel.SONNET]
    claude = replace(
        CLOUD, kind="anthropic", upstream_model=sonnet.model_id, price_in_usd=None, price_out_usd=None
    )
    assert host_price(claude) == sonnet.price
    assert host_price(replace(claude, upstream_model="some-other-model")) is None
    assert host_price(replace(claude, price_in_usd=Decimal(3), price_out_usd=Decimal(9))) == Price.owner(
        Decimal(3), Decimal(9)
    )
    assert host_price(replace(HOST, price_in_usd=Decimal(1))) is None  # half a price is no price
