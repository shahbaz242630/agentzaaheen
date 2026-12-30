"""Work that starts by itself takes turns, across every project of the install (S9).

All projects share one local model, and it has room for about two runs. So only
:data:`AT_ONCE` agent works at a task nobody waits for (its schedule's, a
chain's step, a result the Board sent back) at a time, and the other place stays
free for a person's own question. The others wait in line, first come first
served, before their task is taken: waiting uses up none of a run's time, and a
stop leaves the task queued for the next start.

An agent called away for a person's task (:meth:`Turns.call`) keeps its place.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

AT_ONCE = 1


class Turns:
    """One line for every agent of the install; used from the dashboard's own event loop only."""

    def __init__(self, at_once: int = AT_ONCE) -> None:
        if at_once < 1:
            raise ValueError("at least one must be able to work")
        self._free = at_once
        # Who waits, in order. Its answer: True, it has a turn; False, called away (its place is kept).
        self._line: dict[UUID, asyncio.Future[bool]] = {}

    async def take(self, agent_id: UUID) -> bool:
        """Wait for a turn: ``True`` once it has one (give it back), ``False`` when it was called away."""
        if self._free > 0:  # then nobody in line is waiting: a turn given back goes to the first of them
            self._free -= 1
            self._line.pop(agent_id, None)
            return True
        place: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._line[agent_id] = place  # the same place in line if it had one
        try:
            return await place
        except asyncio.CancelledError:
            self.leave(agent_id)
            if place.done() and not place.cancelled() and place.result():
                self.give_back()  # it was given a turn at the very moment it was stopped
            raise

    def give_back(self) -> None:
        """A turn is over: the first agent still waiting has it."""
        for agent_id, place in self._line.items():
            if not place.done():
                del self._line[agent_id]
                place.set_result(True)
                return
        self._free += 1

    def call(self, agent_id: UUID) -> None:
        """Its queue changed: if it waits in line, it looks again (its place is kept)."""
        place = self._line.get(agent_id)
        if place is not None and not place.done():
            place.set_result(False)

    def leave(self, agent_id: UUID) -> None:
        """It has nothing left to do: its place in line is given up."""
        self._line.pop(agent_id, None)

    @property
    def full(self) -> bool:
        """Whether every turn is taken: the next one to ask waits."""
        return self._free == 0

    def in_line(self, agent_id: UUID) -> bool:
        """Whether it has a place in line, also while it was called away."""
        return agent_id in self._line

    def waits(self, agent_id: UUID) -> bool:
        """Whether it is waiting for its turn now."""
        place = self._line.get(agent_id)
        return place is not None and not place.done()


__all__ = ["AT_ONCE", "Turns"]
