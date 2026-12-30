"""Work that starts by itself takes turns, across every project of the install (S9).

All projects share one local model, and it has room for about two runs. So only
:data:`AT_ONCE` agent works at a task nobody waits for (its schedule's, a
scheduled chain's step, a result the Board sent back) at a time, and the other
place stays free for a person's own question. The others wait in line, before
their task is taken: waiting uses up none of a run's time, and a stop leaves
the task queued for the next start.

The line, in order:

1. A result the Board sent back: it is the same piece of work, nearly done.
2. Everyone else, in the order their work came. An agent called away for a
   person's task (:meth:`Turns.call`) keeps its place.

One rule more: an agent that **reads the others' work** (the daily summary) has
no turn while another agent of its own project still has work of this kind, in
line or going. It waits at most :data:`READER_WAITS_S`; then only its place in
the line counts, so it still works the same night.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import count
from uuid import UUID

AT_ONCE = 1
READER_WAITS_S = 4 * 60 * 60.0


@dataclass
class _Place:
    """One agent's place: ``reader`` and ``front`` are known once its worker has read its queue."""

    project: UUID
    number: int
    settled: bool = False  # its worker has read what waits; until then nobody behind it goes first
    front: bool = False
    reader: bool = False
    since: float | None = None  # when it first asked for a turn
    overdue: bool = False  # a reader that waited its limit: only its place counts now
    turn: asyncio.Future[bool] | None = field(default=None, repr=False)  # none: called away

    @property
    def waits(self) -> bool:
        return self.turn is not None and not self.turn.done()


class Turns:
    """One line for every agent of the install; used from the dashboard's own event loop only."""

    def __init__(self, at_once: int = AT_ONCE, *, reader_waits_s: float = READER_WAITS_S) -> None:
        if at_once < 1:
            raise ValueError("at least one must be able to work")
        self._free = at_once
        self._reader_waits_s = reader_waits_s
        self._line: dict[UUID, _Place] = {}
        self._going: dict[UUID, _Place] = {}
        self._numbers = count()

    def expect(self, agent_id: UUID, project: UUID, *, settled: bool = False) -> None:
        """Work was kept for this agent: it gets its place in line now, if it has none.

        ``settled``: it is busy, so those behind it need not wait to hear what it wants.
        """
        if agent_id not in self._line:
            self._line[agent_id] = _Place(project, next(self._numbers), settled=settled)

    async def take(
        self,
        agent_id: UUID,
        project: UUID,
        *,
        front: bool = False,
        reader: bool = False,
        on_wait: Callable[[], None] | None = None,
    ) -> bool:
        """Wait for a turn: ``True`` once it has one (give it back), ``False`` when it was called away.

        ``on_wait`` is called once, if it has to wait.
        """
        loop = asyncio.get_running_loop()
        self.expect(agent_id, project)
        place = self._line[agent_id]
        place.settled, place.front, place.reader = True, front, reader
        first = place.since is None
        since = place.since = loop.time() if place.since is None else place.since
        turn: asyncio.Future[bool] = loop.create_future()
        place.turn = turn
        late = loop.call_at(since + self._reader_waits_s, self._overdue, place) if reader else None
        self._next()
        if first and not turn.done() and on_wait is not None:
            on_wait()
        try:
            return await turn
        except asyncio.CancelledError:
            if turn.done() and not turn.cancelled() and turn.result():
                self.give_back(agent_id)  # it was given a turn at the very moment it was stopped
            else:
                self.leave(agent_id)
            raise
        finally:
            if late is not None:
                late.cancel()

    def give_back(self, agent_id: UUID) -> None:
        """Its turn is over."""
        if self._going.pop(agent_id, None) is not None:
            self._free += 1
            self._next()

    def call(self, agent_id: UUID) -> None:
        """Its queue changed: if it waits in line, it looks again (its place is kept)."""
        place = self._line.get(agent_id)
        if place is not None and place.turn is not None and not place.turn.done():
            place.turn.set_result(False)

    def away(self, agent_id: UUID) -> None:
        """It works at a person's task first; its place is kept, and others may go meanwhile."""
        place = self._line.get(agent_id)
        if place is not None:
            place.settled, place.turn = True, None
            self._next()

    def leave(self, agent_id: UUID) -> None:
        """It has no work of this kind left: its place in line is given up."""
        if self._line.pop(agent_id, None) is not None:
            self._next()

    def waits(self, agent_id: UUID) -> bool:
        """Whether it is waiting for its turn now."""
        place = self._line.get(agent_id)
        return place is not None and place.waits

    def _overdue(self, place: _Place) -> None:
        place.overdue = True
        self._next()

    def _next(self) -> None:
        """Give each free turn to the first in line that may have it."""
        while self._free > 0:
            for agent_id, place in sorted(self._line.items(), key=lambda i: (not i[1].front, i[1].number)):
                if not place.settled:
                    return  # it says what it wants in a moment, and calls here again
                if place.turn is not None and place.waits and self._may_go(agent_id, place):
                    del self._line[agent_id]
                    self._going[agent_id] = place
                    self._free -= 1
                    place.turn.set_result(True)
                    break
            else:
                return

    def _may_go(self, agent_id: UUID, place: _Place) -> bool:
        if not place.reader or place.overdue:
            return True
        others = [*self._line.items(), *self._going.items()]
        return not any(
            other != agent_id and one.project == place.project and not one.reader for other, one in others
        )


__all__ = ["AT_ONCE", "READER_WAITS_S", "Turns"]
