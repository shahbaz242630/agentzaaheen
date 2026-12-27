"""The meter in front of the model: count, reserve, ask once, settle.

The only place in this app that asks a model. The same for every host: the per-desk call
limit always holds. A cloud host's calls also pass the spending caps, worst case first; a
call to the own server is written down at 0 USD with the note "own server".

A call that has left is **finished and settled at its real cost** even when nobody waits for it
any more (the chat was cleared, the desk was reset or ended). Otherwise somebody could start and
drop calls, each written down at its worst case, and use up the day's money without spending it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from agentzaaheen.core.llm_gateway.email_triage import SYSTEM as SORT_SYSTEM
from agentzaaheen.core.llm_gateway.model_map import cost_micro_usd
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from desk.config import SecretMissingError, Settings
from desk.host import ModelHost, Reply, Where
from desk.limits import Budget, LimitError, worst_case_micro
from desk.turns import Turn, Turns

CLOSE_SECONDS = 8.0  # Docker gives a stopping container ten
MODEL_STOPPED = "model.stopped"  # the answer was cut off or declined
MODEL_NO_COUNTS = "model.no_counts"
_TURNED_AWAY = frozenset({429, 529})  # too busy to begin: no answer was made, so nothing is billed
# Over in a moment, as a rule. Not a timeout: the visitor has waited long enough by then.
_PASSES = frozenset({NetErrorCode.UNAVAILABLE, NetErrorCode.RATE_LIMITED, NetErrorCode.SERVER_ERROR})


class ModelError(Exception):
    """The model gave no usable answer. ``code`` is safe to show; ``micro`` is what the try counted as."""

    def __init__(self, code: str, micro: int) -> None:
        super().__init__(code)
        self.code, self.micro = code, micro


@dataclass(frozen=True)
class Answer:
    """The model's text and what it cost."""

    text: str
    micro: int


def text_bytes(system: str, messages: Sequence[Mapping[str, str]]) -> int:
    """How many bytes of text a request holds."""
    return len(system.encode()) + sum(len(m["content"].encode()) for m in messages)


class Model:
    """Asks the chosen host for one desk at a time, within the limits."""

    def __init__(
        self, settings: Settings, budget: Budget, host: ModelHost, *, organisers: bool = False
    ) -> None:
        self._settings, self._budget, self._host = settings, budget, host
        kept = settings.organiser_calls if organisers else 0
        self._turns = Turns(settings.at_once(settings.calls_at_once), kept=kept, each=settings.visitor_calls)
        self._open: dict[asyncio.Task[Answer], str] = {}  # the calls on their way, and whose they are

    @property
    def label(self) -> str:
        """The model's name for people."""
        return self._host.label

    @property
    def where(self) -> Where:
        """Where the text is processed."""
        return self._host.where

    async def aclose(self) -> None:
        """Give the calls on their way a moment to end and settle, then close the connections."""
        if self._open:
            await asyncio.wait(list(self._open), timeout=CLOSE_SECONDS)
        for call in list(self._open):
            call.cancel()
        await self._host.aclose()

    def _worst(self, size: int, max_tokens: int) -> int:
        """What to set aside: nothing only for the own server; a cloud host without a price is refused."""
        if self._host.where == "own_server":
            return 0
        return worst_case_micro(self._host.price, size, max_tokens)

    def check(self, desk_id: str) -> None:
        """Raise ``LimitError`` if not even the smallest call could be made for this desk now."""
        worst = self._worst(len(SORT_SYSTEM.encode()), self._settings.sort_max_tokens)
        self._budget.check(desk_id, worst, own_server=self._host.where == "own_server")

    def spare(self, desk_id: str) -> bool:
        """Whether enough of this desk's limits is left for a call the work can do without."""
        return self._budget.spare(desk_id)

    async def ask(
        self,
        desk_id: str,
        system: str,
        messages: Sequence[Mapping[str, str]],
        *,
        max_tokens: int,
        effort: str,
    ) -> Answer:
        """One question, one answer. Raises ``LimitError`` (nothing was sent) or :class:`ModelError`.

        A call that did not get through is made again after a short pause. ``micro`` counts every try.
        """
        lost, failed = 0, None
        for pause in (0.0, *self._settings.ask_again_seconds):
            if failed is not None:
                await asyncio.sleep(pause)
            try:
                answer = await self._once(desk_id, system, messages, max_tokens=max_tokens, effort=effort)
            except LimitError:
                if failed is None:
                    raise
                break  # what went wrong first is what the visitor should read
            except ModelError as exc:
                lost += exc.micro
                failed = ModelError(exc.code, lost)
                if exc.code not in _PASSES:
                    break
            else:
                return Answer(answer.text, answer.micro + lost)
        raise failed or ModelError(MODEL_STOPPED, lost)

    async def _once(
        self,
        desk_id: str,
        system: str,
        messages: Sequence[Mapping[str, str]],
        *,
        max_tokens: int,
        effort: str,
    ) -> Answer:
        """One try."""
        who = self._budget.who(desk_id)
        turn = await self._turns.take(who, desk_id)  # dropped while it waits: nothing was reserved or sent
        try:
            own = self._host.where == "own_server"
            worst = self._worst(text_bytes(system, messages), max_tokens)
            reservation = self._budget.reserve(desk_id, worst, own_server=own)
        except BaseException:
            self._turns.give_back(turn)
            raise
        # No await until the task exists, so a reservation always has somebody who settles it.
        asked = self._host.ask(system, messages, max_tokens=max_tokens, effort=effort)
        call = asyncio.create_task(self._finish(asked, reservation, worst, own=own))
        self._open[call] = desk_id
        call.add_done_callback(partial(self._done, turn))
        return await asyncio.shield(call)

    def open_calls(self, desk_id: str) -> int:
        """How many calls of this desk are on their way, those nobody waits for included."""
        return sum(1 for one in self._open.values() if one == desk_id)

    def _done(self, turn: Turn, call: asyncio.Task[Answer]) -> None:
        self._open.pop(call, None)
        self._turns.give_back(turn)
        if not call.cancelled():
            call.exception()  # seen here, so a call nobody waits for ends quietly

    async def _finish(
        self, asked: Coroutine[Any, Any, Reply], reservation: int, worst: int, *, own: bool
    ) -> Answer:
        """Wait for the answer and settle.

        Every way out but a counted answer, or a call that was turned away, keeps the reservation.
        """
        try:
            reply = await asked
        except NetError as exc:
            if exc.status not in _TURNED_AWAY:
                raise ModelError(exc.net_code.value, worst) from None
            self._budget.settle(reservation, 0)
            raise ModelError(exc.net_code.value, 0) from None
        except SecretMissingError as exc:  # no key, so no request left
            self._budget.settle(reservation, 0)
            raise ModelError(exc.code, 0) from None
        micro = 0
        if not own:
            usage = reply.usage
            sent = usage.input_tokens + usage.cache_read_tokens
            if sent + usage.cache_write_5m_tokens + usage.cache_write_1h_tokens <= 0:
                raise ModelError(MODEL_NO_COUNTS, worst)
            micro = cost_micro_usd(self._host.price, usage)
        self._budget.settle(reservation, micro)
        if not reply.finished:
            raise ModelError(MODEL_STOPPED, micro)
        return Answer(reply.text, micro)
