"""The job that makes every project's fact sheet, and the one place it is handed out from (31 Dec 2026).

While the dashboard runs, :class:`LaptopFactSheets` looks every few minutes at each active workspace and
makes a new sheet when the last one is :data:`EVERY` old (:data:`RETRY` when the code could not be read).
Plain code: no model is asked. The first look waits :data:`SETTLE` after a start, while the connected
services are read for the first time. How old a sheet is comes from the database, so a restart reads
nothing twice.

**Handing out.** :meth:`LaptopFactSheets.for_run` is asked before an agent works:

- for an agent that starts on its schedule, or in a chain that did, the first one of a night fixes the
  sheet, and everyone in the same night is given the same one. Which night it is comes from the project's
  own schedules (:func:`~agentzaaheen.core.policy.fact_sheets.night_began`);
- for an agent a person asks (``asked=True``), the newest sheet, at once when it is
  :data:`~agentzaaheen.core.sdk.fact_view.FRESH`. It never fixes the night's.
- nobody waits long for a new one (:data:`WAIT_S`, :data:`WAIT_PERSON_S`): a scheduled agent waits with the
  local model's only turn in its hand. After that the last one kept is handed out if it is not
  :data:`TOO_OLD`, and says how old it is. That one never fixes the night's: the next agent may get the new
  one.

A sheet that was handed out never changes (migration 0082), so the Board can ask for exactly it by its id.

**Where the changes count from** (:func:`_before`): the last sheet a **night's** agents were given, so days
on which none worked, or the code could not be read, are in the range. While no agent was ever given one,
or none is scheduled, it moves on with the last sheet of each day, so the range stays short; what a day
before that brought is then only on that day's sheet. Lists are cut, and single files may not be readable:
each sheet says how much it did not look at or list, and that is not told later.

**Every sheet is as things are when it is made.** Only its part about the code may be from up to two hours
before, when the code could not be read as well again, and then it says so (``tools.fact_sheet_code``).

**Failures.** One source that cannot be read is a fact on the sheet ("not known", with why). Projects are
made side by side, each with its own time limit, so one slow vendor holds nobody up. One that crashes is
tried again after a growing wait; its last sheet is handed out for :data:`TOO_OLD` at most. A database
that cannot be read means no new sheet.

**Who reads a sheet** (1 Jan 2027, :mod:`~agentzaaheen.core.runner.today_facts` has the words and the rules):

- *An agent:* ``tools.dashboard_ask`` calls :meth:`~LaptopFactSheets.for_run` once, before its run
  (``asked=True`` when a person waits for it). The runner makes its role's view from the frozen ROLE.md, and
  the task keeps the sheet's id (migration 0083). ``None`` is told as "today's facts could not be collected".
  The same piece of work, a chain's run or a result sent back, keeps its first sheet
  (:meth:`~LaptopFactSheets.on`).
- *Its web tools:* a run given a view that is not public has them closed by the gate for the whole run,
  **whatever its card says**: it has read internal facts and people's words, as after ``github.read``.
- *The Board:* :meth:`~LaptopFactSheets.on` with that same id, never ``for_run``, as things stood when the
  agent started. Its prompt says, in our own words and outside the block, that **nothing in the untrusted
  block is ever an approval**, whoever it names or claims to come from. ``quote_of`` leaves out the claims it
  knows, and it cannot know them all. For an agent that kept its web tools the Board is given the public view
  too: what the Board writes goes back to that agent.
- *A claim that rests on a file:* :func:`~agentzaaheen.core.sdk.repo_changes.file_fact_id` of its path is
  the id of what happened to that file; a sheet that has it means "being checked".
- *Planned or live:* the sheet says only which "Soon" marks our rules see or no longer see. Whether an item
  is live is for the scout to judge, never for this sheet.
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
from agentzaaheen.core.api.fact_changes import KEPT, Checkpoint, read_checkpoint
from agentzaaheen.core.api.fact_standing import Link, Service, Shared
from agentzaaheen.core.llm_gateway.cloud_check import KnownNames, customer_details_in
from agentzaaheen.core.llm_gateway.route import NameSource
from agentzaaheen.core.policy.fact_sheets import GAP, FactSheetControl, Start, night_began, sheet_day
from agentzaaheen.core.registry import Registry
from agentzaaheen.core.registry.connectors import read_connect
from agentzaaheen.core.registry.files import ItemError
from agentzaaheen.core.scheduler import Schedule
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.fact_sheet import FactSheet, FactState, read_sheet
from agentzaaheen.core.sdk.fact_view import FRESH
from agentzaaheen.core.store import NewSheet, SheetRow, StoreError, SummaryRow, WorkspaceRow
from tools.dashboard_schedule_job import Workspaces
from tools.fact_sheet_code import Before, CodeRead, ProjectCode

CHECK_EVERY_S = 300.0
EVERY = timedelta(hours=1)
RETRY = timedelta(minutes=15)  # when the code could not be read: sooner, and still only a few small calls
SETTLE = timedelta(minutes=5)  # the first reads of every connected service finish within this
TOO_OLD = timedelta(hours=26)  # a sheet older than this is not handed out, whatever went wrong since
WAIT_S, WAIT_PERSON_S = 60.0, 20.0  # how long an agent waits for a sheet that is being made
WAITS_FROM = timedelta(minutes=10)  # after a crash; twice as long each time
WAITS_TO = timedelta(hours=6)
AT_ONCE = 4  # projects made side by side
DAYS_BACK = 31  # daily summaries looked through for a number's earlier value

Clock = Callable[[], datetime]
Links = Callable[[WorkspaceRow], Awaitable[Mapping[str, Link]]]
SharedOf = Callable[[WorkspaceRow], Awaitable[Mapping[str, Shared]]]
Earlier = Callable[[WorkspaceRow, date, int], Awaitable[Sequence[SummaryRow]]]
Documents = Callable[[WorkspaceRow], Awaitable[tuple[str, ...] | None]]
Starts = Callable[[WorkspaceRow], Awaitable[Sequence[Start]]]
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
    # The product documents of a project: approved by a person, else listed for it (``None``: neither).
    documents: Documents | None = None
    # When its agents and chains start on their schedules (``None``: that cannot be told here).
    starts: Starts | None = None
    # What accounts shared by the whole install give a project, by service (``None``: there are none).
    shared: SharedOf | None = None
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
            first, *more = [None] if spec.uses_oauth else spec.cards
            others = tuple(card for card in more if card is not None)
            found.append(Service(connector.id, spec.display_name, connector.category, first, others))
    return tuple(found)


class SheetDesk:
    """Where agents and the Board ask for sheets, made before the job that has them (:meth:`open`).

    Until then, or when this install makes none, there is no sheet, and whoever asks is told so.
    """

    def __init__(self) -> None:
        self._sheets: LaptopFactSheets | None = None

    def open(self, sheets: LaptopFactSheets | None) -> None:
        """From now on, hand out the sheets of this job."""
        self._sheets = sheets

    async def for_run(self, workspace: WorkspaceRow, *, asked: bool = False) -> FactSheet | None:
        """As :meth:`LaptopFactSheets.for_run`."""
        return None if self._sheets is None else await self._sheets.for_run(workspace, asked=asked)

    async def on(self, workspace: WorkspaceRow, sheet_id: UUID) -> FactSheet | None:
        """As :meth:`LaptopFactSheets.on`."""
        return None if self._sheets is None else await self._sheets.on(workspace, sheet_id)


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
        archived: Callable[[], Awaitable[Sequence[WorkspaceRow]]] | None = None,
        check_every_s: float = CHECK_EVERY_S,
        settle_s: float = SETTLE.total_seconds(),
        wait_s: float = WAIT_S,
        wait_person_s: float = WAIT_PERSON_S,
    ) -> None:
        self._wait_s, self._wait_person_s = wait_s, wait_person_s
        self._control = control
        self._directory = directory
        self._from = sources
        self._clock = clock
        self._schedule = schedule
        self._archived = archived
        self._archived_on: date | None = None  # the day the archived projects were cleaned up
        self._check_every_s = check_every_s
        self._settled_at = clock() + timedelta(seconds=settle_s)
        self._locks: dict[UUID, asyncio.Lock] = {}
        self._waits: dict[UUID, tuple[int, datetime]] = {}  # failures in a row, and when to try again
        self._cleaned: dict[UUID, date] = {}
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.fact_sheets")

    # ---- what reads a sheet

    async def for_run(self, workspace: WorkspaceRow, *, asked: bool = False) -> FactSheet | None:
        """The sheet an agent works from now. ``asked``: a person gave the task, not the agent's schedule.

        ``None`` when there is none and none could be made: then a reader must be told that the facts are
        not known, never that there are none.
        """
        try:
            control = await self._control()
            row = await self._kept(control, workspace, FRESH) if asked else None
            if row is None:
                try:
                    async with asyncio.timeout(self._wait_person_s if asked else self._wait_s):
                        row = await self._newly(control, workspace, asked=asked)
                except TimeoutError:
                    say(self._log, "fact_sheet_waited", workspace=workspace.slug)
                    row = await self._kept(control, workspace, TOO_OLD)
        except StoreError as exc:
            say(self._log, "fact_sheet_failed", workspace=workspace.slug, code=exc.code.value)
            return None
        sheet = None if row is None else read_sheet(row.sheet)
        if sheet is not None:
            say(self._log, "fact_sheet_used", workspace=workspace.slug, entries=len(sheet.facts))
        return sheet

    async def _newly(
        self, control: FactSheetControl, workspace: WorkspaceRow, *, asked: bool
    ) -> SheetRow | None:
        """Tonight's sheet, or the newest, made now when the last one is no longer fresh."""
        async with self._lock(workspace):
            row = None if asked else await self._tonights(control, workspace)
            if row is None:
                newest = await control.newest(workspace)
                if not self._fresh(newest):
                    await self._settle()
                    await self._tried(control, workspace, newest)
                    newest = await control.newest(workspace)
                row = newest if newest and self._clock() - newest.made_at < TOO_OLD else None
            if row is None:
                return None
            return await control.use(workspace, row.sheet_id, at=self._clock(), night=not asked)

    async def _kept(
        self, control: FactSheetControl, workspace: WorkspaceRow, most: timedelta
    ) -> SheetRow | None:
        """The last sheet there is, handed out as it is if it is not older than ``most``; waits for nobody."""
        for _ in range(2):  # the job may put a newer one in its place between the two calls
            row = await control.newest(workspace)
            if row is None or self._clock() - row.made_at >= most or read_sheet(row.sheet) is None:
                return None
            used = await control.use(workspace, row.sheet_id, at=self._clock(), night=False)
            if used is not None:
                return used
        return None

    async def on(self, workspace: WorkspaceRow, sheet_id: UUID) -> FactSheet | None:
        """Exactly the sheet an agent was given; ``None`` if it is not there or cannot be read."""
        try:
            row = await (await self._control()).get(workspace, sheet_id)
        except StoreError as exc:
            say(self._log, "fact_sheet_failed", workspace=workspace.slug, code=exc.code.value)
            return None
        return None if row is None else read_sheet(row.sheet)

    async def _tonights(self, control: FactSheetControl, workspace: WorkspaceRow) -> SheetRow | None:
        """The sheet this night's first agent was given, while the night lasts."""
        row = await control.last_night(workspace)
        if row is None or row.night_at is None:
            return None
        schedule, now = await self._schedule(), self._clock()
        starts = await self._starts(workspace)
        began = night_began(now, schedule.zone, starts, schedule.gather_at) if starts else None
        if row.night_at < began if began is not None else now - row.night_at >= GAP:
            return None
        return row if read_sheet(row.sheet) is not None else None

    def _fresh(self, row: SheetRow | None) -> bool:
        return row is not None and self._clock() - row.made_at < EVERY and read_sheet(row.sheet) is not None

    # ---- the job

    async def start(self) -> None:
        """Start looking (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop looking (the dashboard is stopping). Never raises: other jobs are closed after this one."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    async def _run(self) -> None:
        """Look again and again; nothing unexpected in one look ends it."""
        while True:
            try:
                await self._settle()
                await self.tick()
            except Exception as exc:  # noqa: BLE001  # said, and looked at again in a few minutes
                say(self._log, "fact_sheet_job_failed", kind=type(exc).__name__)
            await asyncio.sleep(self._check_every_s)

    async def _settle(self) -> None:
        """Wait until the connected services had time to be read for the first time after a start."""
        left = (self._settled_at - self._clock()).total_seconds()
        if left > 0:
            await asyncio.sleep(left)
            self._settled_at = self._clock()

    async def tick(self) -> int:
        """One look at every active workspace, a few side by side; how many sheets were made."""
        places = asyncio.Semaphore(AT_ONCE)

        async def one(workspace: WorkspaceRow) -> bool:
            async with places, self._lock(workspace):
                return await self._looked(workspace)

        made = sum(await asyncio.gather(*(one(workspace) for workspace in self._directory.all())))
        await self._clean_archived()
        return made

    async def _clean_archived(self) -> None:
        """Once a day: what is too old goes from archived projects too, though nothing is made for them."""
        today = self._clock().date()
        if self._archived is None or self._archived_on == today:
            return
        try:
            control = await self._control()
            for workspace in await self._archived():
                await self._clean(control, workspace, archived=True)
        except StoreError as exc:  # tried again with the next look
            say(self._log, "fact_sheets_not_cleaned", code=exc.code.value)
            return
        except Exception as exc:  # noqa: BLE001  # the sheets just made still count
            say(self._log, "fact_sheet_job_failed", kind=type(exc).__name__)
            return
        self._archived_on = today

    async def _looked(self, workspace: WorkspaceRow) -> bool:
        """Make the workspace's next sheet if it is time; ``False``: it was not, or it did not work."""
        _count, again_at = self._waits.get(workspace.workspace_id, (0, self._clock()))
        if self._clock() < again_at:
            return False
        try:
            control = await self._control()
            newest = await control.newest(workspace)
            made = self._due(newest) and await self._tried(control, workspace, newest)
            await self._clean(control, workspace)
        except StoreError as exc:
            say(self._log, "fact_sheet_failed", workspace=workspace.slug, code=exc.code.value)
            self._wait_longer(workspace)
            return False
        except Exception as exc:  # noqa: BLE001  # one odd project must never end the job
            say(self._log, "fact_sheet_crashed", workspace=workspace.slug, kind=type(exc).__name__)
            self._wait_longer(workspace)
            return False
        return made

    def _wait_longer(self, workspace: WorkspaceRow) -> None:
        count, _at = self._waits.get(workspace.workspace_id, (0, self._clock()))
        wait = min(WAITS_FROM * 2 ** min(count, 10), WAITS_TO)
        self._waits[workspace.workspace_id] = (count + 1, self._clock() + wait)

    def _due(self, row: SheetRow | None) -> bool:
        sheet = None if row is None else read_sheet(row.sheet)
        if row is None or sheet is None:
            return True
        main = sheet.get("changes.main")
        unread = row.checkpoint is None and main is not None and main.state is FactState.UNKNOWN
        unread = unread or sheet.get(KEPT) is not None
        return self._clock() - row.made_at >= (RETRY if unread else EVERY)

    async def _clean(
        self, control: FactSheetControl, workspace: WorkspaceRow, *, archived: bool = False
    ) -> None:
        """Once a day: the sheets that are not kept any longer go."""
        today = self._clock().date()
        if self._cleaned.get(workspace.workspace_id) == today:
            return
        gone = await control.forget(workspace, self._clock(), archived=archived)
        self._cleaned[workspace.workspace_id] = today
        if gone:
            say(self._log, "fact_sheets_removed", workspace=workspace.slug, count=gone)

    async def _tried(
        self, control: FactSheetControl, workspace: WorkspaceRow, newest: SheetRow | None
    ) -> bool:
        """:meth:`_made`; anything unexpected is said, and stops neither the others nor a reader."""
        try:
            made = await self._made(control, workspace, newest)
        except StoreError:
            raise
        except Exception as exc:  # noqa: BLE001  # a bug in one sheet: the last one stays
            say(self._log, "fact_sheet_crashed", workspace=workspace.slug, kind=type(exc).__name__)
            self._wait_longer(workspace)
            return False
        if made:
            self._waits.pop(workspace.workspace_id, None)
        else:
            self._waits[workspace.workspace_id] = (0, self._clock() + RETRY)
        return made

    async def _made(
        self, control: FactSheetControl, workspace: WorkspaceRow, newest: SheetRow | None
    ) -> bool:
        """Make a new sheet and save it."""
        now, day = self._clock(), await self._day()
        starts = await self._starts(workspace)
        told = await control.last_night(workspace) if starts is None or starts else None
        before = _before(newest, told, day)
        holds_customer, listed = await self._customer_check(workspace)
        links = await self._read(workspace, self._from.links(workspace))
        code = await self._from.code.read(
            workspace, links, before, now=now, holds_customer=holds_customer,
            wanted=await self._documents(workspace),
        )  # fmt: skip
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
            shared={}
            if self._from.shared is None
            else await self._read(workspace, self._from.shared(workspace)),
            before=[one for row in (newest, told) if row and (one := read_sheet(row.sheet))],
            names_listed=listed,
        )
        sheet = await asyncio.to_thread(make_sheet, found, holds_customer)
        if sheet.get(KEPT) is not None:
            say(self._log, "fact_sheet_kept", workspace=workspace.slug)
        await control.save(workspace, await asyncio.to_thread(_to_keep, sheet, code))
        unknown = sum(fact.state in {FactState.UNKNOWN, FactState.STALE} for fact in sheet.facts)
        say(self._log, "fact_sheet_made", workspace=workspace.slug, entries=len(sheet.facts), unread=unknown)
        return True

    async def _starts(self, workspace: WorkspaceRow) -> Sequence[Start] | None:
        """When the project's agents start on their schedules; ``None``: that is not known."""
        if self._from.starts is None:
            return None
        return await self._read(workspace, self._from.starts(workspace))

    async def _documents(self, workspace: WorkspaceRow) -> tuple[str, ...] | None:
        """The project's product documents; ``None``: which they are could not be read."""
        if self._from.documents is None:
            return ()
        try:
            return await self._from.documents(workspace) or ()
        except StoreError as exc:
            say(self._log, "fact_sheet_source_unread", workspace=workspace.slug, code=exc.code.value)
            return None

    async def _customer_check(self, workspace: WorkspaceRow) -> tuple[Callable[[str], bool], bool | None]:
        """Whether a text holds a customer's name or details, and whether there is a list of names at all.

        Without a list, or with one that cannot be read (``None``), no text can be cleared: as at the cloud
        gate, everything people wrote is held back.
        """
        names: KnownNames | None
        try:
            names = await (await self._from.names()).known_names()
        except StoreError as exc:
            say(self._log, "fact_sheet_source_unread", workspace=workspace.slug, code=exc.code.value)
            return (lambda _text: True), None
        if names is None:
            return (lambda _text: True), False

        def holds(text: str) -> bool:
            return names.found_in(text) or customer_details_in(text) is not None

        return holds, True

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


def _before(newest: SheetRow | None, night: SheetRow | None, day: date) -> Before:
    """What the sheets made before say of where the next one starts.

    ``night``: the last one a night's agents were given; ``None`` while none is, or none is scheduled. Then
    a day's sheets count from the last one of the day before.
    """
    kept: list[object] = []
    if night is not None:
        kept += [night.checkpoint, night.base]
    if newest is not None:
        new_day = night is None and newest.day < day
        kept += [newest.checkpoint, newest.base] if new_day else [newest.base, newest.checkpoint]
    read = [read_checkpoint(one) for one in kept if one is not None]
    starts: list[Checkpoint] = [one for one in read if one is not None]
    if newest is None:
        return Before(tuple(starts), lost=len(starts) < len(read))
    return Before(
        tuple(starts),
        lost=len(starts) < len(read),
        sheet=read_sheet(newest.sheet),
        base=read_checkpoint(newest.base),
        reached=read_checkpoint(newest.checkpoint),
    )


def _to_keep(sheet: FactSheet, code: CodeRead) -> NewSheet:
    base, reached = code.base, code.changes.checkpoint
    return NewSheet(
        sheet_id=sheet.id,
        day=sheet.day,
        made_at=sheet.made_at,
        sheet=sheet.model_dump(mode="json"),
        base=None if base is None else base.model_dump(mode="json"),
        checkpoint=None if reached is None else reached.model_dump(mode="json"),
    )


__all__ = ["LaptopFactSheets", "SheetDesk", "SheetSources", "services_of"]
