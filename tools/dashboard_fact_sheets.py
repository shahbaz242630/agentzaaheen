"""The job that makes every project's fact sheet, and the one place it is handed out from (31 Dec 2026).

While the dashboard runs, :class:`LaptopFactSheets` looks every few minutes at each active workspace and
makes its sheet of the day again when the last one is :data:`EVERY` old (:data:`RETRY` when the code
could not be read). Plain code: no model is asked. The first look waits :data:`SETTLE` after a start,
while the connected services are read for the first time. How old a sheet is comes from the database, so
a restart reads nothing twice.

:meth:`LaptopFactSheets.for_run` hands the day's sheet to a run or to the Board: it is made first if
there is none, and from then on it never changes that day (migration 0081). So whatever time the first
agent starts, it finds a sheet, and all of a night read the same one.

**Nothing reads a sheet yet.** How it is to be connected:

- *An agent:* ``sheet = await for_run(workspace)`` once, before its run; the prompt gets
  ``role_view(sheet, role_id, tools=tools_of(card), card=card, now=now).text``, with ``card`` the frozen
  ROLE.md; the task keeps ``sheet.day``. ``None`` is told as "today's facts could not be collected".
- *The Board:* ``sheet = await on(workspace, day)`` with that same day, never ``for_run`` (a new day may
  have begun), then ``board_view(sheet, now=<when the agent started>).text``.
- *A claim that rests on a file:* :func:`~agentzaaheen.core.sdk.repo_changes.file_fact_id` of its path is
  the id of what happened to that file; a sheet that has it means "being checked".

A view holds internal facts and people's words, so a run given one has read both, as after an answer of
``github.read``: the gate must close the web tools for it.

One source that cannot be read is a fact on the sheet ("not known", with why). A database that cannot be
read means no new sheet: the last one stays, and it says when it was made. One project's failure never
stops the others.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import UUID

from agentzaaheen.core.api import Portfolio
from agentzaaheen.core.api.fact_builder import Gathered, make_sheet
from agentzaaheen.core.api.fact_changes import read_checkpoint
from agentzaaheen.core.api.fact_standing import Link, Service
from agentzaaheen.core.llm_gateway.cloud_check import KnownNames, customer_details_in
from agentzaaheen.core.llm_gateway.route import NameSource
from agentzaaheen.core.policy.fact_sheets import FactSheetControl, sheet_day
from agentzaaheen.core.registry import Registry
from agentzaaheen.core.registry.connectors import read_connect
from agentzaaheen.core.registry.files import ItemError
from agentzaaheen.core.scheduler import Schedule
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.fact_sheet import FactSheet, FactState, read_sheet
from agentzaaheen.core.store import SheetRow, StoreError, SummaryRow, WorkspaceRow
from tools.dashboard_schedule_job import Workspaces
from tools.fact_sheet_code import Before, ProjectCode

CHECK_EVERY_S = 300.0
EVERY = timedelta(hours=1)
RETRY = timedelta(minutes=15)  # when the code could not be read: sooner, and still only a few small calls
SETTLE = timedelta(minutes=5)  # the first reads of every connected service finish within this
DAYS_BACK = 31  # daily summaries looked through for a number's earlier value

Clock = Callable[[], datetime]
Links = Callable[[WorkspaceRow], Awaitable[Mapping[str, Link]]]
Earlier = Callable[[WorkspaceRow, date, int], Awaitable[Sequence[SummaryRow]]]
Documents = Callable[[WorkspaceRow], Awaitable[tuple[str, ...] | None]]
Counted = Callable[[UUID], Awaitable[int]]  # how many of one kind of thing wait in a workspace


@dataclass(frozen=True)
class SheetSources:
    """Where a sheet's facts come from. Each reads only the one workspace it is asked about."""

    portfolio: Portfolio
    services: Sequence[Service]
    links: Links
    code: ProjectCode
    earlier: Earlier
    names: Callable[[], Awaitable[NameSource]]
    documents: Documents | None = None  # the product documents a person approved
    waiting: Mapping[str, Counted] = field(default_factory=dict)  # by what waits, in our own words


def services_of(
    registry: Registry, plugins: Path, *, off: frozenset[str] = frozenset()
) -> tuple[Service, ...]:
    """Every service a project can connect here, as its manifest describes it.

    A service that is signed in to (a mailbox) fills no card, so only its connection says how it stands.
    """
    found: list[Service] = []
    for connector in registry.connectors:
        folder = plugins / "connectors" / connector.id
        try:
            spec = read_connect(folder) if folder.is_dir() and connector.id not in off else None
        except ItemError:  # the registry said why when it loaded
            continue
        if spec is not None:
            card = None if spec.uses_oauth else spec.cards[0]
            found.append(Service(connector.id, spec.display_name, connector.category, card))
    return tuple(found)


class LaptopFactSheets:
    """Makes and hands out every workspace's fact sheet, inside the server's event loop."""

    def __init__(  # noqa: PLR0913  # the store, whose, the facts' sources, the clock and the owner's day
        self,
        *,
        control: Callable[[], Awaitable[FactSheetControl]],
        directory: Workspaces,
        sources: SheetSources,
        clock: Clock,
        schedule: Callable[[], Awaitable[Schedule]],
        check_every_s: float = CHECK_EVERY_S,
        settle_s: float = SETTLE.total_seconds(),
    ) -> None:
        self._control = control
        self._directory = directory
        self._from = sources
        self._clock = clock
        self._schedule = schedule
        self._check_every_s = check_every_s
        self._settle_s = settle_s
        self._locks: dict[UUID, asyncio.Lock] = {}
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.fact_sheets")

    # ---- what reads a sheet

    async def for_run(self, workspace: WorkspaceRow) -> FactSheet | None:
        """The sheet an agent's run, or the Board, works from now; the same one until the day ends.

        ``None`` when there is none and none could be made: then a reader must be told that the facts of
        today are not known, never that there are none.
        """
        async with self._lock(workspace):
            try:
                control, day = await self._control(), await self._day()
                row = await control.on(workspace, day)
                if row is None or (row.used_at is None and self._clock() - row.made_at >= EVERY):
                    await self._tried(control, workspace, day, row)
                used = await control.use(workspace, day, at=self._clock())
            except StoreError as exc:
                say(self._log, "fact_sheet_failed", workspace=workspace.slug, code=exc.code.value)
                return None
        sheet = None if used is None else read_sheet(used.sheet)
        if sheet is not None:
            say(self._log, "fact_sheet_used", workspace=workspace.slug, entries=len(sheet.facts))
        return sheet

    async def on(self, workspace: WorkspaceRow, day: date) -> FactSheet | None:
        """An earlier day's sheet, to compare with; ``None`` if there is none (any more)."""
        row = await (await self._control()).on(workspace, day)
        return None if row is None else read_sheet(row.sheet)

    # ---- the job

    async def start(self) -> None:
        """Start looking (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop looking (the dashboard is stopping)."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        await asyncio.sleep(self._settle_s)
        while True:
            await self.tick()
            await asyncio.sleep(self._check_every_s)

    async def tick(self) -> int:
        """One look at every active workspace; how many sheets were made."""
        made = 0
        for workspace in self._directory.all():
            try:
                async with self._lock(workspace):
                    control, day = await self._control(), await self._day()
                    row = await control.on(workspace, day)
                    if self._due(row):
                        made += await self._tried(control, workspace, day, row)
                        await self._forget(control, workspace, day, first=row is None)
            except StoreError as exc:
                say(self._log, "fact_sheet_failed", workspace=workspace.slug, code=exc.code.value)
            except Exception as exc:  # noqa: BLE001  # one odd project must never end the job
                say(self._log, "fact_sheet_crashed", workspace=workspace.slug, kind=type(exc).__name__)
        return made

    def _due(self, row: SheetRow | None) -> bool:
        if row is None:
            return True
        if row.used_at is not None:
            return False
        sheet = read_sheet(row.sheet)
        main = None if sheet is None else sheet.get("changes.main")
        unread = row.checkpoint is None and main is not None and main.state is FactState.UNKNOWN
        return self._clock() - row.made_at >= (RETRY if unread else EVERY)

    async def _forget(
        self, control: FactSheetControl, workspace: WorkspaceRow, day: date, *, first: bool
    ) -> None:
        """Once a day, with the day's first sheet: the ones too old to keep go."""
        gone = await control.forget(workspace, day) if first else 0
        if gone:
            say(self._log, "fact_sheets_removed", workspace=workspace.slug, count=gone)

    async def _tried(
        self, control: FactSheetControl, workspace: WorkspaceRow, day: date, row: SheetRow | None
    ) -> bool:
        """:meth:`_made`; anything unexpected is said, and stops neither the others nor a reader."""
        try:
            return await self._made(control, workspace, day, row)
        except StoreError:
            raise
        except Exception as exc:  # noqa: BLE001  # a bug in one sheet: the last one stays
            say(self._log, "fact_sheet_crashed", workspace=workspace.slug, kind=type(exc).__name__)
            return False

    async def _made(
        self, control: FactSheetControl, workspace: WorkspaceRow, day: date, row: SheetRow | None
    ) -> bool:
        """Make the day's sheet and save it; ``False`` if it could not be made or was used meanwhile."""
        now = self._clock()
        last = await control.checked_before(workspace, day)
        before = Before(
            base=None if last is None else read_checkpoint(last.checkpoint),
            today=None if row is None else read_checkpoint(row.checkpoint),
            sheet=None if row is None else read_sheet(row.sheet),
        )
        holds_customer = await self._customer_check(workspace)
        links = await self._read(workspace, self._from.links(workspace))
        documents = None
        if self._from.documents is not None:
            documents = await self._read(workspace, self._from.documents(workspace))
        code = await self._from.code.read(
            workspace, links, before, now=now, holds_customer=holds_customer, wanted=documents or ()
        )
        detail = self._from.portfolio.project(workspace.slug)
        waiting = {
            what: await self._read(workspace, count(workspace.workspace_id))
            for what, count in self._from.waiting.items()
        }
        found = Gathered(
            project=workspace.slug,
            day=day,
            now=now,
            cards=None if detail is None else detail.cards,
            services=self._from.services,
            links=links,
            changes=code.changes.facts,
            pulls=code.pulls,
            earlier=await self._read(workspace, self._from.earlier(workspace, day, DAYS_BACK)),
            waiting=waiting,
        )
        sheet = make_sheet(found, holds_customer)
        kept = code.changes.checkpoint
        saved = await control.save(
            workspace,
            day,
            sheet.model_dump(mode="json"),
            None if kept is None else kept.model_dump(mode="json"),
            made_at=now,
        )
        unknown = sum(fact.state in {FactState.UNKNOWN, FactState.STALE} for fact in sheet.facts)
        say(self._log, "fact_sheet_made", workspace=workspace.slug, entries=len(sheet.facts), unread=unknown)
        return saved

    async def _customer_check(self, workspace: WorkspaceRow) -> Callable[[str], bool]:
        """Whether a text holds a customer's name or details. An unreadable name list holds back all."""
        names: KnownNames | None
        try:
            names = await (await self._from.names()).known_names()
        except StoreError as exc:
            say(self._log, "fact_sheet_failed", workspace=workspace.slug, code=exc.code.value)
            return lambda _text: True

        def holds(text: str) -> bool:
            named = names is not None and names.found_in(text)
            return named or customer_details_in(text) is not None

        return holds

    async def _read[T](self, workspace: WorkspaceRow, call: Awaitable[T]) -> T | None:
        """What ``call`` gives, or ``None`` (said) when the database could not be read."""
        try:
            return await call
        except StoreError as exc:
            say(self._log, "fact_sheet_source_unread", workspace=workspace.slug, code=exc.code.value)
            return None

    async def _day(self) -> date:
        schedule = await self._schedule()
        return sheet_day(self._clock(), schedule.zone, schedule.gather_at)

    def _lock(self, workspace: WorkspaceRow) -> asyncio.Lock:
        """One sheet of a workspace is made at a time: the job and a run may ask together."""
        return self._locks.setdefault(workspace.workspace_id, asyncio.Lock())


__all__ = ["LaptopFactSheets", "SheetSources", "services_of"]
