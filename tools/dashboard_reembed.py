"""Re-reading the knowledge bank for meaning when the meaning model changes (ADR-046 slice 5).

Every passage's meaning is kept with its label, ``<model>@<size>``, and meaning
search compares only passages with the active label (threat T6: two models'
numbers are never mixed). So when the meaning host, its model or its size
changes, the passages kept before are no longer found by meaning, only by
their words. :class:`Reembed` reads them again in the background:

- **From the database, never in place.** A document's passages are read back
  as kept, read for meaning by the new model, and swapped in one transaction
  (``remean``), only if the document did not change meanwhile. The old
  passages, with the old model's meanings, stay until then, so search keeps
  finding them by their words; once swapped, the old meanings are gone.
- **A few at a time.** At most ``PER_ROUND`` passages a round, one request at a
  time, a round every ``EVERY_S``: the meaning host (often a small CPU) is never
  flooded, and the chat's own questions still get through.
- **Resumable.** What is left is read from the rows themselves (their labels),
  so after a restart the job simply carries on.
- **Stops at the first problem**, says why in one plain log line, and tries
  again after ``RETRY_S``: a model that does not answer, a database that cannot
  be read or written, or a host that may not have the documents now (asked of
  ``data_allowed`` before each round; documents need a private host).
- **Shows how far it is**: :meth:`Reembed.progress` gives "N of M" for the
  Models page ("Re-reading N of M passages") while there is anything left.

Documents read for the first time get their meaning from the reading jobs
(``tools.dashboard_knowledge``); this job only moves passages to a new model.
Log lines carry counts only, never a document's words or its numbers.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence

from agentzaaheen.core.llm_gateway.meaning import Meaning
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Shelf, StoreError, Tally

PER_ROUND = 96  # passages read again per round (6 requests of 16; about 30 s on a small CPU)
EVERY_S = 60.0  # between rounds while there is work
FIRST_AFTER_S = 120.0  # the first round waits for the reading jobs' first rounds to settle
IDLE_S = 15 * 60.0  # once every passage has the active label, look again this often
RETRY_S = 15 * 60.0  # after a stop

# Every set of passages to keep at the active label: the Board's and each active workspace's.
ShelvesNow = Callable[[], Awaitable[Sequence[Shelf]]]
# Whether documents may go to the meaning host right now (``LiveGate`` in real use).
Gate = Callable[[], Awaitable[bool]]


class _StopError(Exception):
    """How a round ends early, with its reason in plain words (our own, for the log line)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Reembed:
    """Moves every kept passage to the active meaning label, a few at a time, in the background."""

    def __init__(  # noqa: PLR0913  # the model, the rows, the gate, and how fast
        self,
        meaning: Meaning,
        shelves: ShelvesNow,
        *,
        allowed: Gate | None = None,
        per_round: int = PER_ROUND,
        every_s: float = EVERY_S,
        first_after_s: float = FIRST_AFTER_S,
    ) -> None:
        self._meaning = meaning
        self._shelves = shelves
        self._allowed = allowed
        self._per_round = per_round
        self._every_s = every_s
        self._first_after_s = first_after_s
        self._done = 0
        self._total = 0
        self._working = False  # a re-reading has started and not yet finished
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.knowledge")

    @property
    def label(self) -> str:
        """The active label every passage is moved to."""
        return self._meaning.name

    def progress(self) -> tuple[int, int] | None:
        """Passages with the active label and in all, while any is left; ``None`` when all have it."""
        return (self._done, self._total) if self._done < self._total else None

    async def round(self) -> float:
        """One round: count what is left, read up to ``per_round`` passages again; seconds until the next."""
        try:
            return await self._round()
        except _StopError as stop:
            say(
                self._log,
                "reembed_stopped",
                reason=stop.reason,
                checked=self._done,
                entries=self._total,
                delay_s=round(RETRY_S),
            )
        except StoreError:
            say(
                self._log,
                "reembed_stopped",
                reason="the database could not be read or written",
                checked=self._done,
                entries=self._total,
                delay_s=round(RETRY_S),
            )
        except Exception:  # noqa: BLE001  # the dashboard must keep running; the next round retries
            say(
                self._log,
                "reembed_stopped",
                reason="an unexpected error in our own code",
                checked=self._done,
                entries=self._total,
                delay_s=round(RETRY_S),
            )
        return RETRY_S

    async def _round(self) -> float:
        label = self.label
        shelves = list(await self._shelves())
        tallies: list[Tally] = [await shelf.tally(label) for shelf in shelves]
        self._done = sum(t.meant for t in tallies)
        self._total = sum(t.total for t in tallies)
        if self._done >= self._total:
            self._finish()
            return IDLE_S
        if not self._working:
            self._working = True
            say(self._log, "reembed_started", count=self._total - self._done, entries=self._total)
        if self._allowed is not None and not await self._allowed():
            say(self._log, "meaning_documents_closed")
            return RETRY_S
        moved = await self._read_again(shelves, label)
        if moved == 0:  # nothing could be moved (each document changed meanwhile): look again later
            return IDLE_S
        say(self._log, "reembed_progress", count=moved, checked=self._done, entries=self._total)
        if self._done >= self._total:
            self._finish()
            return IDLE_S
        return self._every_s

    async def _read_again(self, shelves: Sequence[Shelf], label: str) -> int:
        """Up to ``per_round`` passages read again and swapped in, a whole document at a time."""
        budget = self._per_round
        moved = 0
        for shelf in shelves:
            for source in sorted(await shelf.unmeant(label)):
                if budget <= 0:
                    return moved
                kept = await shelf.passages(source)
                if kept is None:
                    continue
                budget -= len(kept.pieces)
                meanings = await self._meaning.of_passages(kept.pieces)
                if meanings is None:  # the model's own line says why (unreachable, wrong size)
                    raise _StopError("the meaning host did not give usable meanings")
                if await shelf.remean(kept, meanings, label):
                    moved += len(kept.pieces)
                    self._done += len(kept.pieces)
        return moved

    def _finish(self) -> None:
        if self._working:
            self._working = False
            say(self._log, "reembed_finished", entries=self._total)

    async def start(self) -> None:
        """Start the rounds (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop the rounds."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        await asyncio.sleep(self._first_after_s)
        while True:
            await asyncio.sleep(await self.round())
