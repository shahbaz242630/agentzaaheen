"""Asking Claude: clear the call, send it through the one door, record what it cost (ADR-033, F10 slice 2a).

:class:`CloudAsk` is the only way a role reaches Claude. It asks the
:class:`~agentzaaheen.core.llm_gateway.route.ModelGate` first; only a cleared call
is sent. The role pack and fixed rules go first as the system prefix (so
they can be cached), the task last. Every call is logged with its role,
model, use, run ID, token counts and cost, never its text.

What comes back is an :class:`Answer` whose ``outcome`` is ``"answered"`` or
a code saying why not. A call that was refused, could not reach Claude, or
that Claude declined is **never** answered by a weaker model instead: the
caller marks its run "did not run" and names it in the briefing.

Every ask that ends without an answer is written to a :class:`MissBook` (the
database's ``model_call_misses`` in real use), codes only, so the morning
briefing can name it (F10 slice 3a). If that write fails, the line
``model_miss_not_recorded`` says so and the caller still gets its answer.

:class:`HostedAsk` (ADR-046 slice 6) is the same path for a level the owner
pointed at a model host of their own choosing: the level is turned into its
host at the moment of the ask (:class:`LevelHosts`), the host into its model
and door, and a level no host does is "did not run" (``model.no_host``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from agentzaaheen.core.llm_gateway.cloud_check import PromptPart
from agentzaaheen.core.llm_gateway.model_map import MODELS, ModelEntry, Usage, usd
from agentzaaheen.core.llm_gateway.route import ModelGate, Refusal
from agentzaaheen.core.llm_gateway.spend import Use
from agentzaaheen.core.sdk import ModelLevel, SourceError, get_logger, say
from agentzaaheen.core.store import MissRow, ModelCallMisses, StoreError

ANSWERED = "answered"
UNREACHABLE = "model.unreachable"
DECLINED = "model.declined"  # Claude's own safety check stopped the answer (stop reason "refusal")


class DoorReply(Protocol):
    """A model's answer and what the call used (``core.net.ClaudeReply`` or ``core.net.HostReply``)."""

    @property
    def text(self) -> str:
        """The answer's text."""
        ...

    @property
    def stop_reason(self) -> str:
        """Why the answer stopped (``refusal``: the model declined)."""
        ...

    @property
    def input_tokens(self) -> int:
        """Tokens read, not from the cache."""
        ...

    @property
    def output_tokens(self) -> int:
        """Tokens written (thinking included)."""
        ...

    @property
    def cache_read_tokens(self) -> int:
        """Tokens read from the cache."""
        ...

    @property
    def cache_write_5m_tokens(self) -> int:
        """Tokens written to the 5-minute cache."""
        ...

    @property
    def cache_write_1h_tokens(self) -> int:
        """Tokens written to the 1-hour cache."""
        ...


class ClaudeDoor(Protocol):
    """A door to one model: Claude (``core.net.ClaudeClient``) or an OpenAI door (``core.net.OpenAIDoor``)."""

    async def message(  # the request's own parts
        self,
        *,
        model: str,
        system: Sequence[str],
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        effort: str | None = None,
    ) -> DoorReply:
        """The model's reply to one request."""
        ...


@dataclass(frozen=True)
class Answer:
    """What happened to one ask: ``outcome`` is ``"answered"`` or why not; ``cost_micro`` is what it cost.

    When Claude could not be reached, ``reason`` is the network's code (``net.auth``,
    ``net.rate_limited``, ...) and ``status`` the HTTP status, if there was one.
    """

    outcome: str
    text: str = ""
    stop_reason: str = ""
    cost_micro: int = 0
    reason: str = ""
    status: int | None = None


class MissBook(Protocol):
    """Where runs that did not run are written (``StoreMisses`` in real use)."""

    async def add(self, miss: MissRow) -> None:
        """Keep one miss."""
        ...


class MemoryMisses:
    """Misses kept in memory (tests, and the dashboard without a database)."""

    def __init__(self) -> None:
        self.misses: list[MissRow] = []

    async def add(self, miss: MissRow) -> None:
        """Keep one miss."""
        self.misses.append(miss)


class StoreMisses:
    """Misses kept in the database (``model_call_misses``): the briefing reads them."""

    def __init__(self, misses: ModelCallMisses) -> None:
        self._misses = misses

    async def add(self, miss: MissRow) -> None:
        """Keep one miss."""
        await self._misses.add(miss)


async def write_miss(  # noqa: PLR0913  # the book, when, what happened and each fact about the call
    misses: MissBook, at: datetime, answer: Answer, *, role: str, use: Use, model: str, run_id: str
) -> None:
    """Write down one ask that ended without an answer, codes only; a failed write is said, never raised."""
    miss = MissRow(
        at=at,
        role=role,
        use=use.value,
        model=model,
        outcome=answer.outcome,
        detail=answer.reason or None,
        run_id=run_id,
    )
    try:
        await misses.add(miss)
    except StoreError as exc:  # the caller still gets its answer; the line says the briefing will miss it
        say(get_logger("agentzaaheen.models"), "model_miss_not_recorded", role=role, run_id=run_id,
            code=exc.code.value)  # fmt: skip


class CloudAsk:
    """Clears, sends and records one Claude call at a time; a run that did not run is written down."""

    def __init__(
        self,
        gate: ModelGate,
        door: ClaudeDoor,
        misses: MissBook,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._gate = gate
        self._door = door
        self._misses = misses
        self._clock = clock

    async def ask(  # noqa: PLR0913  # each is a separate fact about the call
        self,
        *,
        role: str,
        role_level: ModelLevel,
        wanted: ModelLevel,
        use: Use,
        system: Sequence[PromptPart],
        task: Sequence[PromptPart],
        max_output_tokens: int,
        run_id: str,
        effort: str | None = None,
    ) -> Answer:
        """Ask the ``wanted`` level's Claude model, if the gate allows it; write it down if it did not run."""
        if wanted < ModelLevel.SONNET:
            raise ValueError("CloudAsk is for Claude levels only; our own models are asked directly")
        answer = await self._ask(
            role=role,
            role_level=role_level,
            wanted=wanted,
            use=use,
            system=system,
            task=task,
            max_output_tokens=max_output_tokens,
            run_id=run_id,
            effort=effort,
        )
        if answer.outcome != ANSWERED:
            await self._missed(answer, role=role, use=use, model=MODELS[wanted].model_id, run_id=run_id)
        return answer

    async def _missed(self, answer: Answer, *, role: str, use: Use, model: str, run_id: str) -> None:
        await write_miss(self._misses, self._clock(), answer, role=role, use=use, model=model, run_id=run_id)

    async def _ask(  # noqa: PLR0913  # each is a separate fact about the call
        self,
        *,
        role: str,
        role_level: ModelLevel,
        wanted: ModelLevel,
        use: Use,
        system: Sequence[PromptPart],
        task: Sequence[PromptPart],
        max_output_tokens: int,
        run_id: str,
        effort: str | None,
    ) -> Answer:
        cleared = await self._gate.clear(
            role=role,
            role_level=role_level,
            wanted=wanted,
            parts=(*system, *task),
            max_output_tokens=max_output_tokens,
            use=use,
        )
        if cleared.refusal is not None or cleared.model is None:
            return Answer(str(cleared.refusal))
        return await send(
            self._gate,
            self._door,
            cleared.model,
            role=role,
            use=use,
            system=system,
            task=task,
            max_output_tokens=max_output_tokens,
            run_id=run_id,
            effort=effort,
        )


async def send(  # noqa: PLR0913  # the gate, the door, the cleared model and each fact about the call
    gate: ModelGate,
    door: ClaudeDoor,
    model: ModelEntry,
    *,
    role: str,
    use: Use,
    system: Sequence[PromptPart],
    task: Sequence[PromptPart],
    max_output_tokens: int,
    run_id: str,
    effort: str | None,
) -> Answer:
    """Send one cleared call through ``door`` and record what it cost; never retried, no text logged."""
    log = get_logger("agentzaaheen.models")
    try:
        reply = await door.message(
            model=model.model_id,
            system=[part.text for part in system],
            messages=[{"role": "user", "content": "\n\n".join(part.text for part in task)}],
            max_tokens=max_output_tokens,
            effort=effort,
        )
    except SourceError as exc:
        say(
            log,
            "model_cloud_call_failed",
            role=role,
            model=model.model_id,
            use=use.value,
            run_id=run_id,
            code=exc.reason_code,
        )
        return Answer(UNREACHABLE, reason=exc.reason_code, status=exc.status)
    usage = Usage(
        input_tokens=reply.input_tokens,
        output_tokens=reply.output_tokens,
        cache_read_tokens=reply.cache_read_tokens,
        cache_write_5m_tokens=reply.cache_write_5m_tokens,
        cache_write_1h_tokens=reply.cache_write_1h_tokens,
    )
    cost = await gate.record(use, model, usage, len(reply.text), run_id=run_id)
    counts: dict[str, object] = {
        "role": role,
        "model": model.model_id,
        "use": use.value,
        "run_id": run_id,
        "tokens_in": usage.input_tokens,
        "tokens_out": usage.output_tokens,
        "stop": reply.stop_reason,
    }
    if model.cloud:
        cache_write = usage.cache_write_5m_tokens + usage.cache_write_1h_tokens
        say(log, "model_cloud_call_done", cache_read=usage.cache_read_tokens, cache_write=cache_write,
            cost_usd=usd(cost), **counts)  # fmt: skip
    else:
        say(log, "model_hosted_call_done", **counts)
    if reply.stop_reason == "refusal":
        return Answer(DECLINED, stop_reason=reply.stop_reason, cost_micro=cost)
    return Answer(ANSWERED, reply.text, reply.stop_reason, cost)


class Hosted(Protocol):
    """One level's model host as it is right now (ADR-046 slice 6): what the gate weighs, and its door.

    ``entry`` names the host by its label (``model_id``), says whether it is ``cloud`` (customer data may
    not go to it right now: anything not proven private) and carries the owner's price; ``door`` opens a
    client for that one host, its key opened for each call.
    """

    @property
    def entry(self) -> ModelEntry:
        """The level, the host's label, whether it is cloud right now, and its price."""
        ...

    def door(self) -> AbstractAsyncContextManager[ClaudeDoor]:
        """A door to this host for one ask (closed afterwards)."""
        ...


class LevelHosts(Protocol):
    """Which host does each level right now (``core.policy.model_routes.RowLevels`` in real use)."""

    async def hosted(self, level: ModelLevel) -> Hosted | None:
        """The host doing ``level`` now, or ``None`` when no host does it (or the rows could not be read)."""
        ...


NO_HOST_MODEL = "no-host"  # what a run that found no host is written down under (an id-shaped name)


class HostedAsk:
    """Asks a level's own host (ADR-046 slice 6): level, then host, then model; did-not-run when none.

    The host is read **at the moment of the ask**, so a job moved on the Models page is used at once.
    A level no host does is never answered by another level's host: the run is written down as "did not
    run" (``model.no_host``), as ADR-033's fallback rule says. Everything else is :class:`CloudAsk`'s
    path: the gate (with the host's trust and price), the door, the cost.
    """

    def __init__(
        self,
        gate: ModelGate,
        levels: LevelHosts,
        misses: MissBook,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._gate = gate
        self._levels = levels
        self._misses = misses
        self._clock = clock
        self._log = get_logger("agentzaaheen.models")

    async def ask(  # noqa: PLR0913  # each is a separate fact about the call
        self,
        *,
        role: str,
        role_level: ModelLevel,
        wanted: ModelLevel,
        use: Use,
        system: Sequence[PromptPart],
        task: Sequence[PromptPart],
        max_output_tokens: int,
        run_id: str,
        effort: str | None = None,
    ) -> Answer:
        """Ask the host doing ``wanted`` now, if there is one and the gate allows it; else write it down."""
        hosted = await self._levels.hosted(wanted)
        if hosted is None:
            say(self._log, "model_level_no_host", role=role, model_level=int(wanted), run_id=run_id)
            answer = Answer(Refusal.NO_HOST.value)
            await self._missed(answer, role=role, use=use, model=NO_HOST_MODEL, run_id=run_id)
            return answer
        entry = hosted.entry
        cleared = await self._gate.clear_hosted(
            role=role,
            role_level=role_level,
            model=entry,
            parts=(*system, *task),
            max_output_tokens=max_output_tokens,
            use=use,
        )
        if cleared.refusal is not None or cleared.model is None:
            answer = Answer(str(cleared.refusal))
        else:
            answer = await self._through_door(
                hosted,
                cleared.model,
                role=role,
                use=use,
                system=system,
                task=task,
                max_output_tokens=max_output_tokens,
                run_id=run_id,
                effort=effort,
            )
        if answer.outcome != ANSWERED:
            await self._missed(answer, role=role, use=use, model=entry.model_id, run_id=run_id)
        return answer

    async def _through_door(  # noqa: PLR0913  # the host, the cleared model and each fact about the call
        self,
        hosted: Hosted,
        model: ModelEntry,
        *,
        role: str,
        use: Use,
        system: Sequence[PromptPart],
        task: Sequence[PromptPart],
        max_output_tokens: int,
        run_id: str,
        effort: str | None,
    ) -> Answer:
        """Open the host's door and send; a door that cannot be opened (its address refused) did not run."""
        try:
            door_for_ask = hosted.door()
        except SourceError as exc:
            say(self._log, "model_cloud_call_failed", role=role, model=model.model_id, use=use.value,
                run_id=run_id, code=exc.reason_code)  # fmt: skip
            return Answer(UNREACHABLE, reason=exc.reason_code, status=exc.status)
        async with door_for_ask as door:
            return await send(
                self._gate,
                door,
                model,
                role=role,
                use=use,
                system=system,
                task=task,
                max_output_tokens=max_output_tokens,
                run_id=run_id,
                effort=effort,
            )

    async def _missed(self, answer: Answer, *, role: str, use: Use, model: str, run_id: str) -> None:
        await write_miss(self._misses, self._clock(), answer, role=role, use=use, model=model, run_id=run_id)
