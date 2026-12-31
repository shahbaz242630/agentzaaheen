"""Reading every connector a customer connected, on its own schedule, with no restart (F21).

:class:`ConnectorManager` runs **one asyncio task per live connection**:

- it reads once at start, then every ``reread`` the connector's ``connect:``
  block asks for. Each read opens the key from the vault for that read alone
  and drops it after: the key is never kept between reads, in a closure, an
  attribute, a log line or an error;
- a good read is shown on the dashboard (a card board, in real use
  :class:`~agentzaaheen.core.api.live.LivePortfolio`) and written down
  (``read.ok``); a read that fails keeps the last good one on show, which turns
  "unknown" by its freshness rule, and writes down why;
- after ``fail_after`` failed reads in a row the connection is marked
  ``failing`` (it keeps being read, and goes back to ``live`` by itself once a
  read works);
- every ``recheck`` (a day by default) it runs the connector's **write probe**
  again through an injected checker (``core.policy.connections``, slice 4):
  vendors let a key's permissions be changed later, and a key that can now
  write is stopped at once, marked ``refused_now_writes`` and its card hidden.
  For a service that allows no write probe (``write_probe: unavailable``) the
  checker runs the read probe instead and the write stays unverified
  (``probe.write_unverified``).

A connector with **no key** (``key_format: none``, uptime) opens nothing from
the vault: each read gets a client made from the connection's own addresses
(the injected ``keyless_client``, a ``core.net.PublicStatusProbe`` in real use),
and there is no daily re-check (there is no key whose permissions could change).

:meth:`ConnectorManager.reconcile` (every 60 seconds in :meth:`run`) starts a
task for each new live connection and stops the ones that were disconnected or
removed. The runner never sees the vault: the key comes from an injected
opener (the broker's ``open_credential`` in real use) and goes straight into an
injected client's secret headers.

**A shared account** (the SDK's ``SharedSource``: one Healthchecks project holding
the checks of several products) is read whole by each of its connections, and
each workspace's card shows only the items that belong to it
(:func:`~agentzaaheen.core.sdk.owner_of`: the owner's assignment, then a tag, then
a name), worked out from every active workspace's own slug, name and tag and the
owner's assignments (an :class:`OwnerLedger`). The items read are kept in memory
only, so :meth:`ConnectorManager.unowned` can list the ones that belong to no
workspace for the owner; :meth:`ConnectorManager.read_again` reads a connector
again at once after an assignment.

Log lines name the connector and the project's slug, and carry reason codes and
counts only: never a key, a setting or a vendor's words.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast, runtime_checkable
from uuid import UUID

from pydantic import SecretStr

from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import (
    WRITE_UNVERIFIED,
    BackendState,
    CardRecipe,
    Connectable,
    ConnectorBatch,
    JsonReader,
    OwnerMark,
    Owners,
    ProbeKind,
    ProbeResult,
    ProbeVerdict,
    QuickState,
    SharedItem,
    SharedSource,
    SourceError,
    SourceErrorCode,
    card_recipes,
    get_logger,
    owned_by,
    say,
    unowned,
)
from agentzaaheen.core.store import AllAssignments, AllConnections, ConnectionRow, Connections, Scoped
from agentzaaheen.core.store.connections import ConnectionStatus, check_code
from agentzaaheen.core.store.workspaces import WorkspaceRows

READ_OK = "read.ok"
READ_FAILED = "read.failed"
READ_CRASHED = "read.crashed"
WRITE_REFUSED = "probe.write_refused"
KEY_CAN_WRITE = "probe.key_can_write"
WRITE_UNEXPECTED = "probe.write_unexpected"
READ_PASSED = "probe.read_passed"
READ_UNEXPECTED = "probe.read_unexpected"
FAIL_AFTER = 3  # failed reads in a row before a connection is marked failing
RECONCILE_EVERY = timedelta(seconds=60)
STATE_EVERY = timedelta(seconds=45)  # how often only a backend's state is read: a pause is told in a minute
# For a connection whose state is read often: one read may take this long, so one that hangs never holds up
# the next for longer.
READ_LIMIT_S = 45.0
STATE_LIMIT_S = 20.0
SLOW_DOWN = tuple(timedelta(minutes=m) for m in (1, 2, 4, 8, 15))  # no reads after each "too many requests"
MANAGER = "system:connector-manager"
_UNKNOWN = "unknown"

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]
# Opens a connection's key from the vault for one use; the caller drops it straight after.
OpenKey = Callable[[ConnectionRow], Awaitable[SecretStr]]
# The core's read-only HTTP client for a connector, with the key in its secret headers, closed after the read.
ClientFor = Callable[[str, SecretStr], AbstractAsyncContextManager[JsonReader]]
# Runs a connection's write probe again with the key given (``core.policy.connections.recheck_probe``):
# the read probe instead, for a service that allows no write probe.
Recheck = Callable[[ConnectionRow, SecretStr], Awaitable[ProbeResult]]
NowWrites = Callable[[ConnectionRow], Awaitable[None]]
# The client for a connection with no key (uptime): made from its own settings (the addresses it may ask),
# closed after the read. In real use a ``core.net.PublicStatusProbe``.
KeylessClientFor = Callable[[ConnectionRow], AbstractAsyncContextManager[JsonReader]]


def utc_now() -> datetime:
    """The time now, in UTC."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class Plug:
    """A connectable connector: its ``connect.py`` and how often to read and re-check it."""

    connectable: Connectable
    reread: timedelta
    recheck: timedelta = timedelta(days=1)
    keyless: bool = False  # ``key_format: none``: no key to open, nothing to re-check

    @classmethod
    def from_spec(cls, connectable: Connectable, spec: ConnectSpec) -> Plug:
        """The plug a connector's ``connect:`` block describes."""
        return cls(connectable, spec.reread, spec.recheck, keyless=spec.keyless)


class CardBoard(Protocol):
    """Where reads are shown (``core.api.live.LivePortfolio`` in real use)."""

    def show(  # noqa: PLR0913  # where, which connector, and what it read
        self,
        project_id: str,
        connector: str,
        recipe: CardRecipe | Sequence[CardRecipe],
        batch: ConnectorBatch,
        *,
        read_at: datetime,
        schedule: timedelta,
    ) -> None:
        """Show ``connector``'s newest good read (one card or several) on the project ``project_id``."""
        ...

    def fail(self, project_id: str, connector: str, code: str) -> None:
        """A read failed: keep the last good one, or show why if there is none."""
        ...

    def saw_state(self, project_id: str, connector: str, state: BackendState) -> None:
        """A backend's state was read alone, between full reads."""
        ...

    def hide(self, project_id: str, connector: str) -> None:
        """Stop showing ``connector`` on the project."""
        ...


class ConnectionLedger(Protocol):
    """Where connections are listed and their reads, probes and status written down (:class:`StoreLedger`)."""

    async def live(self) -> Sequence[ConnectionRow]:
        """Every live connection of the tenant."""
        ...

    async def slugs(self) -> Mapping[UUID, str]:
        """Each active workspace's slug, by workspace id."""
        ...

    async def status(self, row: ConnectionRow) -> ConnectionStatus | None:
        """The connection's status now, or ``None`` if it is gone (or was replaced by a new one)."""
        ...

    async def record_read(self, row: ConnectionRow, code: str, *, at: datetime) -> None:
        """Write down how the newest read went."""
        ...

    async def record_probe(self, row: ConnectionRow, codes: Sequence[str], *, at: datetime) -> None:
        """Write down what the newest probe said."""
        ...

    async def set_status(self, row: ConnectionRow, status: ConnectionStatus, *, at: datetime) -> bool:
        """Move the connection to ``status``; False if it may not (or is already there)."""
        ...


@dataclass(frozen=True)
class OwnerBook:
    """What the shared-account rule is worked out from, for one connector.

    Every active workspace (id, slug, name), the settings of each one's connection of it, and the
    owner's assignments (item key to workspace id).
    """

    workspaces: tuple[tuple[UUID, str, str], ...]
    settings: Mapping[UUID, Mapping[str, object]]
    assigned: Mapping[str, UUID]


@runtime_checkable
class OwnerLedger(Protocol):
    """A ledger that also knows who owns a shared account's items (:class:`StoreLedger`)."""

    async def owner_book(self, connector: str) -> OwnerBook:
        """Every active workspace, its connection's settings for ``connector``, and the assignments."""
        ...


def owners_from(book: OwnerBook, shared: SharedSource) -> Owners:
    """The SDK's :class:`Owners` for one connector.

    Each workspace's mark (its tag from its own connection's settings, else its slug) and the
    assignments by slug.
    """
    slugs = {workspace_id: slug for workspace_id, slug, _ in book.workspaces}
    marks = tuple(
        OwnerMark(slug=slug, name=name, tag=shared.tag_of(_plain(book.settings.get(workspace_id, {}))))
        for workspace_id, slug, name in book.workspaces
    )
    assigned = {
        key: slugs[workspace_id] for key, workspace_id in book.assigned.items() if workspace_id in slugs
    }
    return Owners(marks=marks, assigned=assigned)


@dataclass(frozen=True)
class UnownedGroup:
    """One shared connector's items that belong to no workspace (in memory only: names are never stored)."""

    connector: str
    items: tuple[SharedItem, ...]


@dataclass(frozen=True)
class UnownedItems:
    """The items of every shared account that belong to no workspace. ``checked`` False: none read yet."""

    checked: bool
    groups: tuple[UnownedGroup, ...] = ()


class StoreLedger:
    """The ledger in the database: each workspace's connections behind its own wall (ADR-039)."""

    def __init__(self, scope: Scoped, *, by: str = MANAGER) -> None:
        self._scope = scope
        self._by = by

    async def live(self) -> Sequence[ConnectionRow]:
        """Every live connection of the tenant's active workspaces."""
        return await AllConnections(self._scope).list_live_all()

    async def slugs(self) -> Mapping[UUID, str]:
        """Each active workspace's slug, by workspace id."""
        return {w.workspace_id: w.slug for w in await WorkspaceRows(self._scope).workspaces()}

    async def owner_book(self, connector: str) -> OwnerBook:
        """Every active workspace, its live connection's settings for ``connector``, and the assignments."""
        workspaces = await WorkspaceRows(self._scope).workspaces()
        rows = [
            row for row in await AllConnections(self._scope).list_live_all() if row.connector == connector
        ]
        return OwnerBook(
            workspaces=tuple((w.workspace_id, w.slug, w.name) for w in workspaces),
            settings={row.project_id: row.settings for row in rows},
            assigned=await AllAssignments(self._scope).of(connector),
        )

    async def status(self, row: ConnectionRow) -> ConnectionStatus | None:
        """The status of this very connection now (``None`` if gone or replaced by a newer one)."""
        now = await self._here(row).get(row.connector)
        return None if now is None or now.id != row.id else now.status

    async def record_read(self, row: ConnectionRow, code: str, *, at: datetime) -> None:
        """Write down how the newest read went."""
        await self._here(row).record_read(row.connector, code, at=at)

    async def record_probe(self, row: ConnectionRow, codes: Sequence[str], *, at: datetime) -> None:
        """Write down what the newest probe said."""
        await self._here(row).record_probe(row.connector, codes, at=at)

    async def set_status(self, row: ConnectionRow, status: ConnectionStatus, *, at: datetime) -> bool:
        """Move the connection to ``status``, as the manager."""
        return await self._here(row).set_status(row.connector, status, by=self._by, at=at)

    def _here(self, row: ConnectionRow) -> Connections:
        return Connections(self._scope.within(row.project_id))


@dataclass(frozen=True)
class _Tools:
    """What every watch shares: the outside world, injected."""

    ledger: ConnectionLedger
    board: CardBoard
    open_key: OpenKey
    client_for: ClientFor
    recheck: Recheck | None
    now_writes: NowWrites | None
    clock: Clock
    sleep: Sleep
    fail_after: int
    keyless_client: KeylessClientFor | None = None


def _settings(row: ConnectionRow) -> dict[str, str | tuple[str, ...]]:
    """A connection's settings as a connector reads them: text, or a tuple of texts for a list."""
    return _plain(row.settings)


def _plain(settings: Mapping[str, object]) -> dict[str, str | tuple[str, ...]]:
    out: dict[str, str | tuple[str, ...]] = {}
    for name, value in settings.items():
        out[name] = tuple(str(item) for item in value) if isinstance(value, list | tuple) else str(value)
    return out


def _safe_code(code: str) -> str:
    """``code`` if it is a short reason code the ledger accepts, otherwise ``read.failed``."""
    try:
        return check_code(code)
    except ValueError:
        return READ_FAILED


class _Watch:
    """One connection's reader: reads on schedule and re-checks its key, until stopped."""

    def __init__(self, row: ConnectionRow, slug: str | None, plug: Plug, tools: _Tools) -> None:
        self.row = row
        self.slug = slug
        self.plug = plug
        self.tools = tools
        self.failures = 0
        self.failing = False
        self.stopped_for_writing = False
        self._log = get_logger("agentzaaheen.connections")
        self.task: asyncio.Task[None] | None = None
        # A shared account (SharedSource): every item of its newest good read, in memory only.
        self.items: tuple[SharedItem, ...] | None = None
        self._unowned: int | None = None
        self._reading = asyncio.Lock()  # one read of this connection at a time, whoever asked for it
        self._slowed = 0  # "too many requests" in a row
        self._quiet_until: datetime | None = None

    @property
    def project(self) -> str:
        """The project's slug for log lines."""
        return self.slug or _UNKNOWN

    async def run(self) -> None:
        """Read now and on schedule; re-check the key on its schedule; end if the key can now write.

        A backend's state is also read alone each :data:`STATE_EVERY` between two full reads. After "too
        many requests" nothing is read until the pause is over.
        """
        tools = self.tools
        next_read = tools.clock()
        quick = isinstance(self.plug.connectable, QuickState) and self.plug.reread > STATE_EVERY
        next_check = self.row.last_probe_at + self.plug.recheck
        next_state = next_read
        checks = tools.recheck is not None and not self.plug.keyless  # no key: nothing to re-check
        while True:
            if tools.clock() >= next_read:
                await self.read_once()
                next_read = self._not_before(tools.clock() + self.plug.reread)
                next_state = self._not_before(tools.clock() + STATE_EVERY)
            elif quick and tools.clock() >= next_state:
                await self.state_once()
                next_state = self._not_before(tools.clock() + STATE_EVERY)
                next_read = self._not_before(next_read)
            if checks and tools.clock() >= next_check:
                if await self.check_once():
                    return
                next_check = tools.clock() + self.plug.recheck
            due = min(next_read, next_check) if checks else next_read
            due = min(due, next_state) if quick else due
            await tools.sleep(max((due - tools.clock()).total_seconds(), 0.0))

    def _not_before(self, when: datetime) -> datetime:
        """``when``, or the end of the pause the service asked for if that is later."""
        return when if self._quiet_until is None else max(when, self._quiet_until)

    def _paced(self, code: str | None) -> None:
        """Take in how a read went: each "too many requests" in a row makes the pause longer."""
        if code != SourceErrorCode.RATE_LIMITED.value:
            self._slowed, self._quiet_until = 0, None
            return
        gap = SLOW_DOWN[min(self._slowed, len(SLOW_DOWN) - 1)]
        self._slowed += 1
        self._quiet_until = self.tools.clock() + gap
        say(self._log, "connector_slowed", source=self.row.connector, project=self.project,
            delay_s=int(gap.total_seconds()))  # fmt: skip

    async def state_once(self) -> None:
        """Only the backend's state, read alone. One that fails says nothing: the full read judges that."""
        reader, now = self.plug.connectable, self.tools.clock()
        if not isinstance(reader, QuickState):  # pragma: no cover  # run() asked already
            return
        async with self._reading:
            try:
                async with asyncio.timeout(STATE_LIMIT_S):
                    key = await self.tools.open_key(self.row)
                    async with self.tools.client_for(self.row.connector, key) as http:
                        del key  # as in ``_read``: only the client's secret headers hold it
                        state = await reader.read_state(http, _settings(self.row), now)
            except Exception as exc:  # noqa: BLE001  # a state not read is read again in a minute
                self._paced(exc.code.value if isinstance(exc, SourceError) else None)
                say(self._log, "connector_state_unread", source=self.row.connector, project=self.project,
                    kind=type(exc).__name__)  # fmt: skip
            else:
                self._paced(None)
                if self.slug is not None:
                    self.tools.board.saw_state(self.slug, self.row.connector, state)

    async def read_once(self) -> None:
        """One read: shown and written down when good; on failure the last good read stays."""
        async with self._reading:
            await self._read_in_full()

    async def _read_in_time(self, now: datetime) -> ConnectorBatch:
        if not isinstance(self.plug.connectable, QuickState):
            return await self._read(now)  # a long history may take its time
        try:
            async with asyncio.timeout(READ_LIMIT_S):
                return await self._read(now)
        except TimeoutError:
            raise SourceError(SourceErrorCode.UNAVAILABLE, "the read took too long") from None

    async def _read_in_full(self) -> None:
        now = self.tools.clock()
        try:
            batch = await self._read_in_time(now)
            recipes = card_recipes(self.plug.connectable, batch)
        except SourceError as exc:
            self._paced(exc.code.value)
            await self._failed(_safe_code(exc.reason_code), kind=None)
        except Exception as exc:  # noqa: BLE001  # one odd connector must never stop the manager
            await self._failed(READ_CRASHED, kind=type(exc).__name__)
        else:
            self._paced(None)
            await self._worked(recipes, batch, now)

    @property
    def shared(self) -> SharedSource | None:
        """The connector as a shared account, when it is one and the ledger knows the owners."""
        connectable = self.plug.connectable
        if (
            isinstance(connectable, SharedSource)
            and isinstance(self.tools.ledger, OwnerLedger)
            and not self.plug.keyless
        ):
            return connectable
        return None

    async def _read(self, now: datetime) -> ConnectorBatch:
        shared = self.shared
        if shared is not None:
            return await self._read_shared(shared, now)
        if self.plug.keyless:  # no key to open: a client made from the connection's own addresses
            if self.tools.keyless_client is None:
                raise SourceError(SourceErrorCode.REFUSED, "no client for a connection with no key")
            async with self.tools.keyless_client(self.row) as http:
                return await self.plug.connectable.reader(http, _settings(self.row), now)
        key = await self.tools.open_key(self.row)
        async with self.tools.client_for(self.row.connector, key) as http:
            del key  # only the client's secret headers hold it, until the client closes after this read
            return await self.plug.connectable.reader(http, _settings(self.row), now)

    async def _read_shared(self, shared: SharedSource, now: datetime) -> ConnectorBatch:
        """Every item of the account; the batch keeps only the ones that belong to this workspace."""
        # ``shared`` is only given when the ledger is an OwnerLedger (see where the watch is made).
        ledger = cast("OwnerLedger", self.tools.ledger)
        owners = owners_from(await ledger.owner_book(self.row.connector), shared)
        key = await self.tools.open_key(self.row)
        async with self.tools.client_for(self.row.connector, key) as http:
            del key  # only the client's secret headers hold it, until the client closes after this read
            read = await shared.shared_read(http, _settings(self.row), now)
        self.items = read.items
        mine = owned_by(read.items, owners, self.slug) if self.slug is not None else frozenset()
        left = len(unowned(read.items, owners))
        if left != self._unowned:
            self._unowned = left
            say(
                self._log,
                "shared_items_sorted",
                source=self.row.connector,
                project=self.project,
                checks=len(mine),
                count=left,
            )
        return read.keep(mine)

    async def _worked(self, recipes: tuple[CardRecipe, ...], batch: ConnectorBatch, now: datetime) -> None:
        row, tools = self.row, self.tools
        if self.slug is not None:
            tools.board.show(self.slug, row.connector, recipes, batch, read_at=now, schedule=self.plug.reread)
        first = row.last_read_at is None and self.failures == 0 and not self.failing
        self.failures = 0
        await self._note("record a read", tools.ledger.record_read(row, READ_OK, at=now))
        if self.failing:
            self.failing = False
            await self._note("mark a connection live", tools.ledger.set_status(row, "live", at=now))
            say(self._log, "connector_reading_again", source=row.connector, project=self.project)
        elif first:
            self.row = _read_at(row, now)
            say(self._log, "connector_live", source=row.connector, project=self.project)

    async def _failed(self, code: str, *, kind: str | None) -> None:
        row, tools = self.row, self.tools
        self.failures += 1
        now = tools.clock()
        if self.slug is not None:
            tools.board.fail(self.slug, row.connector, code)
        if kind is None:
            say(
                self._log,
                "connector_read_failed",
                source=row.connector,
                project=self.project,
                code=code,
                attempt=self.failures,
            )
        else:
            say(
                self._log,
                "connector_read_crashed",
                source=row.connector,
                project=self.project,
                kind=kind,
                attempt=self.failures,
            )
        await self._note("record a read", tools.ledger.record_read(row, code, at=now))
        if self.failures >= tools.fail_after and not self.failing:
            self.failing = True
            await self._note("mark a connection failing", tools.ledger.set_status(row, "failing", at=now))
            say(
                self._log,
                "connector_failing",
                source=row.connector,
                project=self.project,
                attempt=self.failures,
            )

    async def check_once(self) -> bool:  # noqa: PLR0911  # one return per outcome, read top to bottom
        """Run the write probe again. True when the key can now write (reading has stopped)."""
        row, tools = self.row, self.tools
        if tools.recheck is None:
            return False
        try:
            key = await tools.open_key(row)
            try:
                result = await tools.recheck(row, key)
            finally:
                del key
        except SourceError as exc:
            self._recheck_failed("no answer", _safe_code(exc.reason_code))
            return False
        except Exception as exc:  # noqa: BLE001  # a broken check must never stop the reads
            self._recheck_failed("no answer", _safe_code(f"check.{type(exc).__name__.lower()}"))
            return False
        now = tools.clock()
        status = "no answer" if result.status is None else str(result.status)
        if result.probe is ProbeKind.READ:  # a service with no write probe: read again, writes unverified
            await self._read_rechecked(result, status, now)
            return False
        if result.verdict is ProbeVerdict.REFUSED_AS_EXPECTED:
            await self._note("record a probe", tools.ledger.record_probe(row, [WRITE_REFUSED], at=now))
            return False
        if result.verdict is ProbeVerdict.KEY_CAN_WRITE:
            await self._note("record a probe", tools.ledger.record_probe(row, [KEY_CAN_WRITE], at=now))
            await self._note(
                "stop a key that can write", tools.ledger.set_status(row, "refused_now_writes", at=now)
            )
            if self.slug is not None:
                tools.board.hide(self.slug, row.connector)
            self.stopped_for_writing = True
            say(self._log, "connector_now_writes", source=row.connector, project=self.project, status=status)
            if tools.now_writes is not None:
                await self._note("send the alert", tools.now_writes(row))
            return True
        await self._note("record a probe", tools.ledger.record_probe(row, [WRITE_UNEXPECTED], at=now))
        self._recheck_failed(status, result.code or "no_code")
        return False

    async def _read_rechecked(self, result: ProbeResult, status: str, now: datetime) -> None:
        """Write down a read-only re-check (no write probe possible): read passed, writes unverified."""
        row, tools = self.row, self.tools
        if result.verdict is ProbeVerdict.PASSED:
            codes = [READ_PASSED, WRITE_UNVERIFIED]
            await self._note("record a probe", tools.ledger.record_probe(row, codes, at=now))
            return
        await self._note("record a probe", tools.ledger.record_probe(row, [READ_UNEXPECTED], at=now))
        self._recheck_failed(status, result.code or "no_code", kind="read")

    def _recheck_failed(self, status: str, code: str, *, kind: str = "write") -> None:
        say(
            self._log,
            "connector_recheck_failed",
            source=self.row.connector,
            project=self.project,
            kind=kind,
            status=status,
            code=code,
        )

    async def _note(self, stage: str, step: Awaitable[object]) -> None:
        """Run one write to the ledger; a failure is said and never stops the reads."""
        try:
            await step
        except Exception as exc:  # noqa: BLE001  # the database being away must not stop the cards
            say(self._log, "connector_manager_failed", stage=stage, kind=type(exc).__name__)


def _read_at(row: ConnectionRow, at: datetime) -> ConnectionRow:
    """``row`` as it is once its first read is written down."""
    return replace(row, last_read_at=at, last_read_code=READ_OK)


def _same(a: ConnectionRow, b: ConnectionRow) -> bool:
    """The same connection with the same key and settings (a rotation or new settings restart the reader)."""
    return a.id == b.id and a.rotated_at == b.rotated_at and a.settings == b.settings


class ConnectorManager:
    """One reader task per live connection; :meth:`reconcile` keeps the tasks in step with the ledger.

    ``plugs`` are the connectable connectors by id. ``recheck`` is the daily
    write-probe check (``None``: no re-check, until slice 4 provides it);
    ``now_writes`` is told when a key turns out to be able to write (the phone
    alert in real use).
    """

    def __init__(  # noqa: PLR0913  # the ledger, the connectors, the board, then the injected world
        self,
        ledger: ConnectionLedger,
        plugs: Mapping[str, Plug],
        board: CardBoard,
        *,
        open_key: OpenKey,
        client_for: ClientFor,
        recheck: Recheck | None = None,
        now_writes: NowWrites | None = None,
        clock: Clock = utc_now,
        sleep: Sleep = asyncio.sleep,
        fail_after: int = FAIL_AFTER,
        reconcile_every: timedelta = RECONCILE_EVERY,
        keyless_client: KeylessClientFor | None = None,
    ) -> None:
        if fail_after < 1:
            raise ValueError("fail_after is at least 1")
        self._plugs = dict(plugs)
        self._tools = _Tools(
            ledger, board, open_key, client_for, recheck, now_writes, clock, sleep, fail_after, keyless_client
        )
        self._every = reconcile_every
        self._watches: dict[tuple[UUID, str], _Watch] = {}
        self._log = get_logger("agentzaaheen.connections")

    @property
    def running(self) -> frozenset[tuple[UUID, str]]:
        """The ``(workspace id, connector)`` pairs being read now."""
        return frozenset(key for key, watch in self._watches.items() if not _done(watch))

    async def start(self, row: ConnectionRow, slug: str | None = None) -> bool:
        """Start reading ``row`` (restarting it if its key or settings changed). False if it cannot be read.

        ``slug`` is its project's slug, where its card is shown.
        """
        key = (row.project_id, row.connector)
        watch = self._watches.get(key)
        if watch is not None and _same(watch.row, row):
            if watch.stopped_for_writing:  # the same key that could write: only a new key reads again
                return False
            if not _done(watch) and watch.slug == slug:
                return True
        if watch is not None:
            await self.stop(*key)
        plug = self._plugs.get(row.connector)
        if plug is None:
            say(self._log, "connector_not_installed", source=row.connector, project=slug or _UNKNOWN)
            return False
        watch = _Watch(row, slug, plug, self._tools)
        watch.task = asyncio.create_task(watch.run(), name=f"connector-{row.connector}")
        self._watches[key] = watch
        return True

    async def stop(self, workspace: UUID, connector: str) -> bool:
        """Stop reading ``connector`` for ``workspace`` and take its card down. False if it was not read."""
        watch = self._watches.pop((workspace, connector), None)
        if watch is None:
            return False
        if watch.task is not None and not watch.task.done():
            watch.task.cancel()
            await asyncio.gather(watch.task, return_exceptions=True)
        if watch.slug is not None:
            self._tools.board.hide(watch.slug, connector)
        return True

    async def unowned(self) -> UnownedItems:
        """The items of every shared account read so far that belong to no workspace, each once.

        Worked out now, from the newest reads and today's workspaces and assignments, so an
        assignment shows at once.
        """
        found: dict[str, tuple[SharedSource, list[SharedItem]]] = {}
        for (_, connector), watch in self._watches.items():
            shared = watch.shared
            if shared is None or watch.items is None or _done(watch):
                continue
            found.setdefault(connector, (shared, []))[1].extend(watch.items)
        ledger = self._tools.ledger
        if not found or not isinstance(ledger, OwnerLedger):
            return UnownedItems(checked=False)
        groups = []
        for connector, (shared, items) in sorted(found.items()):
            owners = owners_from(await ledger.owner_book(connector), shared)
            left = unowned(items, owners)
            if left:
                groups.append(UnownedGroup(connector, left))
        return UnownedItems(checked=True, groups=tuple(groups))

    def items_of(self, connector: str) -> tuple[SharedItem, ...]:
        """Every item of ``connector``'s newest reads (each once, by key): what an assignment may name."""
        seen: dict[str, SharedItem] = {}
        for (_, name), watch in self._watches.items():
            if name == connector and watch.items is not None and not _done(watch):
                for item in watch.items:
                    seen.setdefault(item.key, item)
        return tuple(seen.values())

    async def read_again(self, connector: str) -> None:
        """Read every live connection of ``connector`` again now (after an assignment changed its cards)."""
        for (_, name), watch in list(self._watches.items()):
            if name == connector and not _done(watch):
                await watch.read_once()

    async def reconcile(self) -> None:
        """Start a reader for each new live connection; stop the ones no longer live.

        A connection this manager marked ``failing`` is still read (so it can
        come back by itself) while the ledger says it is failing.
        """
        rows = await self._tools.ledger.live()
        slugs = await self._tools.ledger.slugs()
        wanted = {(row.project_id, row.connector): row for row in rows}
        for key, watch in list(self._watches.items()):
            if _done(watch):
                refused = watch.stopped_for_writing and key in wanted and _same(watch.row, wanted[key])
                if not refused:  # a key that could write stays refused even if its status was not saved
                    self._watches.pop(key)
            elif key not in wanted and not (
                watch.failing and await self._tools.ledger.status(watch.row) == "failing"
            ):
                await self.stop(*key)
        for row in wanted.values():
            await self.start(row, slugs.get(row.project_id))

    async def run(self) -> None:
        """Reconcile now and then every 60 seconds, until cancelled (then every reader stops)."""
        try:
            while True:
                try:
                    await self.reconcile()
                except Exception as exc:  # noqa: BLE001  # try again next round; the readers go on
                    say(
                        self._log,
                        "connector_manager_failed",
                        stage="check the connections",
                        kind=type(exc).__name__,
                    )
                await self._tools.sleep(self._every.total_seconds())
        finally:
            await self.close()

    async def close(self) -> None:
        """Stop every reader."""
        for workspace, connector in list(self._watches):
            await self.stop(workspace, connector)


def _done(watch: _Watch) -> bool:
    return watch.task is None or watch.task.done()
