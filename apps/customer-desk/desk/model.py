"""The meter in front of the model: count, reserve, ask once, settle.

The only place in this app that asks a model. The same for every host: the per-desk call
limit always holds. A cloud host's calls also pass the spending caps, worst case first; a
call to the own server is written down at 0 USD with the note "own server".
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agentzaaheen.core.llm_gateway.email_triage import SYSTEM as SORT_SYSTEM
from agentzaaheen.core.llm_gateway.model_map import cost_micro_usd
from agentzaaheen.core.net.errors import NetError
from desk.config import SecretMissingError, Settings
from desk.host import ModelHost, Where
from desk.limits import Budget, worst_case_micro

MODEL_STOPPED = "model.stopped"  # the answer was cut off or declined
MODEL_NO_COUNTS = "model.no_counts"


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

    def __init__(self, settings: Settings, budget: Budget, host: ModelHost) -> None:
        self._settings, self._budget, self._host = settings, budget, host
        self._slots = asyncio.Semaphore(settings.at_once(settings.calls_at_once))

    @property
    def label(self) -> str:
        """The model's name for people."""
        return self._host.label

    @property
    def where(self) -> Where:
        """Where the text is processed."""
        return self._host.where

    async def aclose(self) -> None:
        """Close the connections."""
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

    async def ask(
        self,
        desk_id: str,
        system: str,
        messages: Sequence[Mapping[str, str]],
        *,
        max_tokens: int,
        effort: str,
    ) -> Answer:
        """One question, one answer. Raises ``LimitError`` (nothing was sent) or :class:`ModelError`."""
        own = self._host.where == "own_server"
        async with self._slots:
            worst = self._worst(text_bytes(system, messages), max_tokens)
            reservation = self._budget.reserve(desk_id, worst, own_server=own)
            # From here every way out but a counted answer leaves the whole reservation spent.
            try:
                reply = await self._host.ask(system, messages, max_tokens=max_tokens, effort=effort)
            except NetError as exc:
                raise ModelError(exc.net_code.value, worst) from None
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
