"""A level asked on the host the owner chose (ADR-046 slice 6): level, host, model; did-not-run when none.

A fake door and fake level hosts stand in for ``core.net.OpenAIDoor`` and the tenant's rows: no network,
no key. Each rule is reached on purpose: no host is "did not run" (never another level's host); a cloud
host gets the customer-data check and the caps at the owner's price; a cloud host with no price is
refused before anything is weighed; a private host costs nothing; a door that cannot be opened did not
run; and the text of a prompt or an answer is never logged.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from agentzaaheen.core.llm_gateway import (
    Answer,
    ClaudeDoor,
    FixedNames,
    HostedAsk,
    KnownNames,
    MemoryBook,
    MemoryMisses,
    ModelEntry,
    ModelGate,
    Price,
    PromptPart,
    Refusal,
    SpendLedger,
    Use,
)
from agentzaaheen.core.llm_gateway.model_map import Usage, cost_micro_usd
from agentzaaheen.core.llm_gateway.report import WHY
from agentzaaheen.core.net import HostReply, NetError, NetErrorCode
from agentzaaheen.core.sdk import DataClass, ModelLevel, install_log_sink
from tests.fixtures.name_prints import PRINTER

DEC = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
PACK = PromptPart("You review code. You only read and draft.", DataClass.INTERNAL)
TASK = PromptPart("Two tests failed on the sample project this week.", DataClass.INTERNAL)
CUSTOMER = PromptPart("Sample Customer Person is unhappy.", DataClass.INTERNAL)
REPLY = HostReply(text="Fix the first test.", stop_reason="stop", input_tokens=1_000, output_tokens=200)
PRICE = Price.owner(Decimal(2), Decimal(8))


@pytest.fixture
def lines() -> Iterator[list[dict[str, object]]]:
    found: list[dict[str, object]] = []
    install_log_sink(lambda line: found.append(dict(line)))
    yield found
    install_log_sink(None)


class FakeDoor:
    def __init__(self, reply: HostReply | Exception = REPLY) -> None:
        self.reply = reply
        self.calls: list[dict[str, object]] = []
        self.closed = False

    async def message(  # mirrors the door
        self,
        *,
        model: str,
        system: Sequence[str],
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        effort: str | None = None,
    ) -> HostReply:
        self.calls.append({"model": model, "system": list(system), "messages": list(messages)})
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@dataclass(frozen=True)
class FakeHosted:
    entry: ModelEntry
    door_used: FakeDoor
    refuse_open: bool = False

    def door(self) -> AbstractAsyncContextManager[ClaudeDoor]:
        if self.refuse_open:
            raise NetError(NetErrorCode.BLOCKED, "the address is refused")

        @asynccontextmanager
        async def opened() -> AsyncIterator[ClaudeDoor]:
            try:
                yield self.door_used
            finally:
                self.door_used.closed = True

        return opened()


@dataclass
class FakeLevels:
    by_level: dict[ModelLevel, FakeHosted] = field(default_factory=dict)
    asked: list[ModelLevel] = field(default_factory=list)

    async def hosted(self, level: ModelLevel) -> FakeHosted | None:
        self.asked.append(level)
        return self.by_level.get(level)


def setup(levels: FakeLevels) -> tuple[HostedAsk, SpendLedger, MemoryMisses]:
    ledger = SpendLedger(MemoryBook(), clock=lambda: DEC)
    gate = ModelGate(ledger, FixedNames(KnownNames.of(["Sample Customer Person"], PRINTER)))
    misses = MemoryMisses()
    return HostedAsk(gate, levels, misses, clock=lambda: DEC), ledger, misses


def ask(
    asker: HostedAsk, *, wanted: ModelLevel = ModelLevel.SONNET, task: tuple[PromptPart, ...] = (TASK,)
) -> Answer:
    return asyncio.run(
        asker.ask(
            role="code-reviewer",
            role_level=ModelLevel.OPUS,
            wanted=wanted,
            use=Use.CODE_REVIEW,
            system=(PACK,),
            task=task,
            max_output_tokens=500,
            run_id="run-7",
        )
    )


def entry(*, cloud: bool, price: Price | None, level: ModelLevel = ModelLevel.SONNET) -> ModelEntry:
    return ModelEntry(level, "office-cloud", cloud=cloud, price=price)


def test_a_level_no_host_does_did_not_run_and_is_written_down(lines: list[dict[str, object]]) -> None:
    levels = FakeLevels({ModelLevel.OPUS: FakeHosted(entry(cloud=True, price=PRICE), FakeDoor())})
    asker, _, misses = setup(levels)
    assert ask(asker) == Answer(Refusal.NO_HOST.value)
    assert levels.asked == [ModelLevel.SONNET]  # never another level's host
    [miss] = misses.misses
    assert (miss.model, miss.outcome, miss.role, miss.run_id) == (
        "no-host",
        "model.no_host",
        "code-reviewer",
        "run-7",
    )
    assert any(line["event"] == "model_level_no_host" for line in lines)
    assert WHY[Refusal.NO_HOST.value] == "no model host is set for its level"


def test_a_cloud_host_is_asked_at_the_owners_price_and_the_cost_counts(
    lines: list[dict[str, object]],
) -> None:
    door = FakeDoor()
    asker, ledger, misses = setup(
        FakeLevels({ModelLevel.SONNET: FakeHosted(entry(cloud=True, price=PRICE), door)})
    )
    answer = ask(asker)
    expected = cost_micro_usd(PRICE, Usage(input_tokens=1_000, output_tokens=200))
    assert answer == Answer("answered", "Fix the first test.", "stop", expected)
    assert expected == 3_600  # 1,000 x 2 + 200 x 8, in millionths of a USD
    [call] = door.calls
    assert (call["model"], call["system"]) == ("office-cloud", [PACK.text])
    assert door.closed
    assert asyncio.run(ledger.allows(Use.CODE_REVIEW, 0)).spent_micro == expected
    assert misses.misses == []
    done = lines[-1]
    assert (done["event"], done["model"], done["cost_usd"]) == (
        "model_cloud_call_done",
        "office-cloud",
        "0.0036",
    )
    written = json.dumps(lines)
    assert TASK.text not in written
    assert PACK.text not in written
    assert REPLY.text not in written


def test_a_cloud_host_never_gets_customer_data() -> None:
    door = FakeDoor()
    asker, _, misses = setup(
        FakeLevels({ModelLevel.SONNET: FakeHosted(entry(cloud=True, price=PRICE), door)})
    )
    assert ask(asker, task=(TASK, CUSTOMER)).outcome == Refusal.CUSTOMER_DATA.value
    assert door.calls == []
    assert [m.outcome for m in misses.misses] == ["model.customer_data"]


def test_a_cloud_host_with_no_price_is_refused_before_anything(lines: list[dict[str, object]]) -> None:
    door = FakeDoor()
    asker, _, misses = setup(FakeLevels({ModelLevel.SONNET: FakeHosted(entry(cloud=True, price=None), door)}))
    assert ask(asker).outcome == Refusal.NO_PRICE.value
    assert door.calls == []
    assert [(m.model, m.outcome) for m in misses.misses] == [("office-cloud", "model.no_price")]
    assert any(line["event"] == "model_no_price_refused" for line in lines)
    assert "price" in WHY[Refusal.NO_PRICE.value]


def test_a_private_host_costs_nothing_and_may_read_customer_data(lines: list[dict[str, object]]) -> None:
    door = FakeDoor()
    private = FakeHosted(entry(cloud=False, price=None, level=ModelLevel.OPUS), door)
    asker, ledger, _ = setup(FakeLevels({ModelLevel.OPUS: private}))
    answer = ask(asker, wanted=ModelLevel.OPUS, task=(TASK, CUSTOMER))
    assert (answer.outcome, answer.cost_micro) == ("answered", 0)
    assert asyncio.run(ledger.allows(Use.CODE_REVIEW, 0)).spent_micro == 0
    assert lines[-1]["event"] == "model_hosted_call_done"


def test_a_level_above_the_role_is_refused_and_level_0_has_no_model() -> None:
    door = FakeDoor()
    levels = FakeLevels(
        {
            ModelLevel.OPUS: FakeHosted(entry(cloud=True, price=PRICE, level=ModelLevel.OPUS), door),
            ModelLevel.CODE: FakeHosted(entry(cloud=True, price=None, level=ModelLevel.CODE), door),
        }
    )
    asker, _, _ = setup(levels)
    above = asyncio.run(
        asker.ask(
            role="code-reviewer",
            role_level=ModelLevel.SONNET,
            wanted=ModelLevel.OPUS,
            use=Use.CODE_REVIEW,
            system=(PACK,),
            task=(TASK,),
            max_output_tokens=10,
            run_id="run-8",
        )
    )
    assert above.outcome == Refusal.ABOVE_ROLE.value
    assert ask(asker, wanted=ModelLevel.CODE).outcome == Refusal.NO_MODEL.value
    assert door.calls == []


def test_a_door_that_cannot_open_or_answer_did_not_run() -> None:
    refused = FakeHosted(entry(cloud=True, price=PRICE), FakeDoor(), refuse_open=True)
    asker, _, misses = setup(FakeLevels({ModelLevel.SONNET: refused}))
    answer = ask(asker)
    assert (answer.outcome, answer.reason) == ("model.unreachable", "net.blocked")
    failing = FakeHosted(entry(cloud=True, price=PRICE), FakeDoor(NetError(NetErrorCode.TIMEOUT, "slow")))
    asker, _, misses2 = setup(FakeLevels({ModelLevel.SONNET: failing}))
    assert ask(asker).reason == "net.timeout"
    assert [m.outcome for m in [*misses.misses, *misses2.misses]] == ["model.unreachable"] * 2


def test_a_model_that_declines_is_said_so() -> None:
    declined = HostReply(text="", stop_reason="refusal", input_tokens=10, output_tokens=0)
    asker, _, misses = setup(
        FakeLevels({ModelLevel.SONNET: FakeHosted(entry(cloud=True, price=PRICE), FakeDoor(declined))})
    )
    assert ask(asker).outcome == "model.declined"
    assert [m.outcome for m in misses.misses] == ["model.declined"]


def test_an_owner_price_never_under_counts_a_cached_token() -> None:
    price = Price.owner(Decimal("1.5"), Decimal(6))
    assert (price.input, price.output, price.cache_read) == (Decimal("1.5"), Decimal(6), Decimal("1.5"))
    assert (price.cache_write_5m, price.cache_write_1h) == (Decimal("1.875"), Decimal(3))
