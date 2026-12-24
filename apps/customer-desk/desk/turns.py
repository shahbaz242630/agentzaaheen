"""Whose turn it is, when more is wanted at once than there is room for.

One :class:`Turns` stands in front of the model and one in front of the reading of files. The
organisers go first and have places of their own; among the visitors the address with the least
going on is next, so nobody's many desks can make one other desk wait behind all of them.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from desk.limits import GUEST, Who


@dataclass(eq=False)
class Turn:
    """One wish for a place, waiting or under way."""

    who: Who
    desk_id: str
    given: asyncio.Future[None] = field(default_factory=lambda: asyncio.get_running_loop().create_future())


class Turns:
    """``places`` at once. ``kept`` of them only for organisers; one address gets ``each`` at most."""

    def __init__(self, places: int, *, kept: int = 0, each: int | None = None) -> None:
        self._places = places
        self._for_guests = max(1, places - kept)
        self._each = each
        self._waiting: list[Turn] = []  # in the order they came
        self._under_way: list[Turn] = []

    def waiting(self, role: str) -> int:
        """How many of this kind wait for a place."""
        return sum(1 for one in self._waiting if one.who.role == role)

    async def take(self, who: Who, desk_id: str) -> Turn:
        """Wait for a place. Every turn taken must be given back."""
        turn = Turn(who, desk_id)
        self._waiting.append(turn)
        self._go_on()
        try:
            await turn.given
        except asyncio.CancelledError:
            self.give_back(turn)
            raise
        return turn

    def give_back(self, turn: Turn) -> None:
        """This one is done, or no longer wanted."""
        for held in (self._waiting, self._under_way):
            if turn in held:
                held.remove(turn)
        self._go_on()

    @asynccontextmanager
    async def turn(self, who: Who, desk_id: str) -> AsyncIterator[None]:
        """A place for the length of a ``with``."""
        mine = await self.take(who, desk_id)
        try:
            yield
        finally:
            self.give_back(mine)

    def _go_on(self) -> None:
        while (one := self._next()) is not None:
            self._waiting.remove(one)
            self._under_way.append(one)
            if not one.given.done():  # one dropped just now gives its place back itself
                one.given.set_result(None)

    def _next(self) -> Turn | None:
        if len(self._under_way) >= self._places:
            return None
        organisers = [one for one in self._waiting if one.who.role != GUEST]
        if organisers:
            return organisers[0]
        guests = [one for one in self._under_way if one.who.role == GUEST]
        if len(guests) >= self._for_guests:
            return None
        busy, desks = Counter(one.who.visitor for one in guests), Counter(one.desk_id for one in guests)
        free = [
            one
            for one in self._waiting
            if self._each is None or not one.who.visitor or busy[one.who.visitor] < self._each
        ]
        return min(free, key=lambda one: (busy[one.who.visitor], desks[one.desk_id]), default=None)
