"""The Board reviewer's wiring on the laptop (ADR-049 slice d), over fakes: no database, network or key."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway import KnownNames, ModelGate
from agentzaaheen.core.llm_gateway.board_review import REVIEWER, GatedReviewModel
from agentzaaheen.core.net import ClaudeClient, NetError
from agentzaaheen.core.policy import ClaudeKeyStatus
from agentzaaheen.core.runner.chain_review import ANSWER_SHAPE, BoardReviewer
from tools.dashboard_review import LaptopReviewModel, board_reviewer, reviewer_rules

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


class KeyControl:
    def __init__(self, saved: bool) -> None:
        self.saved = saved
        self.opened = 0

    async def status(self) -> ClaudeKeyStatus:
        return ClaudeKeyStatus(vault=True, saved=self.saved, saved_at=NOW if self.saved else None)

    def key_source(self) -> Any:
        async def opened() -> SecretStr:
            self.opened += 1
            return SecretStr("test-key-not-real")

        return opened


class Scope:
    tenant_id = UUID(int=1)


class Db:
    def scoped(self, tenant_id: UUID) -> Scope:
        return Scope()


class Names:
    async def known_names(self) -> KnownNames:
        return KnownNames.empty()


class Switches:
    def __init__(self, saved: bool) -> None:
        self.key = KeyControl(saved)

    async def claude_key_control(self) -> KeyControl:
        return self.key

    async def database(self) -> Db:
        return Db()

    async def name_source(self) -> Names:
        return Names()

    async def team_found(self, *_: object) -> list[object]:
        return []


def test_the_rules_are_the_shipped_starter_pack() -> None:
    rules = reviewer_rules()
    assert rules is not None
    assert set(rules) == {"ROLE.md", "authority.md", "instructions.md"}
    assert rules["ROLE.md"].startswith("# Board Reviewer")


def test_with_no_claude_key_there_is_no_reviewer_model() -> None:
    model = LaptopReviewModel(Switches(saved=False), clock=lambda: NOW)  # type: ignore[arg-type]
    assert asyncio.run(model()) is None


def test_with_a_key_the_model_is_claude_behind_the_gate_its_key_opened_per_call() -> None:
    switches = Switches(saved=True)
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(401)

    model = LaptopReviewModel(switches, clock=lambda: NOW, transport=httpx.MockTransport(answer))  # type: ignore[arg-type]
    assert isinstance(asyncio.run(model()), GatedReviewModel)
    assert isinstance(asyncio.run(model._gate()), ModelGate)
    door = model._door()
    assert isinstance(door, ClaudeClient)
    assert switches.key.opened == 0  # nothing is opened until a call is made

    async def call() -> None:
        async with model._door() as opened:
            await opened.message(model=REVIEWER.model_id, system=["x"], messages=[], max_tokens=10)

    with pytest.raises(NetError):
        asyncio.run(call())
    assert switches.key.opened >= 1
    assert sent  # it went to the (mock) Claude door


def test_the_reviewer_is_built_with_the_starter_rules() -> None:
    built = board_reviewer(Switches(saved=False), clock=lambda: NOW)  # type: ignore[arg-type]
    assert isinstance(built, BoardReviewer)
    assert built._rules is not None
    assert built._rules.endswith(ANSWER_SHAPE)
    assert built._team is not None  # the team's findings a result passes on are read
