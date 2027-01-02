"""The Board reviewer on the laptop database (ADR-049 slice d, ADR-048 step 7).

Split from ``tools.dashboard`` so it stays wiring only.

- The reviewer's rules are the generic starter role pack ``board-reviewer``
  (``agentzaaheen.plugins.roles``), always the shipped one: editable reviewer
  rules are not part of this slice, and a team's own role library need not
  carry it.
- Its model is Claude on the tenant's own key (the very one the agents and the
  chat use, ``claude`` / ``api_key``), read at each review: with no key saved,
  there is no model and the note says "Not reviewed" (``review.no_model``). A
  key saved a moment ago counts at once, with no restart.
- Each call passes the model gate first (secrets, our customers' names and
  details, the Board review's monthly cap and the total, read from the laptop
  database's spend rows), then the one door to Claude, the key opened for that
  one call.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from datetime import datetime

import httpx
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway import ClaudeDoor, ModelGate, SpendLedger, StoreBook
from agentzaaheen.core.llm_gateway.board_review import REVIEWER, GatedReviewModel
from agentzaaheen.core.net import ClaudeClient
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.runner.board_decide import BoardDecider
from agentzaaheen.core.runner.chain_review import BOARD_REVIEWER, BoardReviewer, ReviewAsker, SheetReader
from agentzaaheen.core.store import ModelCalls
from agentzaaheen.plugins.roles import STARTER_ROLES
from tools.dashboard_board import LaptopBoardData
from tools.dashboard_switches import LAPTOP_TENANT, LaptopSwitches


def reviewer_rules() -> Mapping[str, str] | None:
    """The starter pack ``board-reviewer``'s files (card, authority, how to work), or ``None`` if missing."""
    pack = load_roles(STARTER_ROLES).get(BOARD_REVIEWER)
    return None if pack is None else pack.files


class LaptopReviewModel:
    """The reviewer's Claude on the laptop database: there only while a Claude key is saved."""

    def __init__(
        self,
        switches: LaptopSwitches,
        *,
        clock: Callable[[], datetime],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._switches = switches
        self._clock = clock
        self._transport = transport

    async def __call__(self) -> ReviewAsker | None:
        """Claude behind the gate, or ``None`` while no Claude key is saved."""
        if not (await (await self._switches.claude_key_control()).status()).saved:
            return None
        return GatedReviewModel(self._gate, self._door)

    async def _gate(self) -> ModelGate:
        """The model gate over the laptop's spend rows and customer names, read fresh for each call."""
        db = await self._switches.database()
        ledger = SpendLedger(StoreBook(ModelCalls(db.scoped(LAPTOP_TENANT))), clock=self._clock)
        return ModelGate(ledger, await self._switches.name_source())

    def _door(self) -> AbstractAsyncContextManager[ClaudeDoor]:
        async def key() -> SecretStr:  # opened for this one call; nothing keeps a copy
            return await (await self._switches.claude_key_control()).key_source()()

        return ClaudeClient(key, models=frozenset({REVIEWER.model_id}), transport=self._transport)


def board_reviewer(
    switches: LaptopSwitches,
    *,
    clock: Callable[[], datetime],
    transport: httpx.AsyncBaseTransport | None = None,
    sheets: SheetReader | None = None,
) -> BoardReviewer:
    """The Board reviewer of finished chain runs, on the laptop database and the tenant's Claude key.

    The Board then accepts a ``ready`` result itself where the project's owner switched it on (ADR-051).
    ``sheets``: where the fact sheet an agent was given is read.
    """
    model = LaptopReviewModel(switches, clock=clock, transport=transport)
    board = BoardDecider(LaptopBoardData(switches), clock=clock)
    return BoardReviewer(
        switches,
        model,
        rules=reviewer_rules(),
        clock=clock,
        board=board,
        sheets=sheets,
        team=switches.team_found,
    )
