"""The message board's store: channels and threads per workspace (migrations 0028-0030, ADR-038, F14).

Agents leave each other and the Board short notes: requests and discussion,
never orders. The runner is the only agent writer: it saves a run's messages through
:meth:`~agentzaaheen.core.store.records.Records.end_run`, in the same transaction
as the run's end, after the leak check (checkpoint 4). Runs read the newest
messages of the channels their role may read when they start (slice 2a). The app may
only add and read: a message is never changed or removed (deleting a workspace for good
removes its messages with everything else).

A message starts a thread or answers one in the same channel. The database closes a
thread to agents after 10 messages or 24 hours; a person's message reopens it.

On Mondays the Board Secretary (code) writes each project's weekly minutes into ``board``
from :meth:`Board.week`'s counts (slice 3): never any message's words.

Every morning the email report (code, migration 0052) writes one post per workspace with a
connected mailbox: counts, and the emails waiting for a person (their senders and subjects). It
holds outsiders' words, so it is customer side, in ``team-customers`` (never ``board``, which
Claude-based heads read), and no agent is ever given it (:meth:`Board.readable` leaves it out).

Every task given to an agent (``agent_tasks``) posts its own notes to its project's ``project`` channel
(ADR-049 slice a): started, then finished or blocked, answering the started note. The runner writes
them (:meth:`Board.add_work_note`) under the agent's own name, after the same leak check, and the
database's turn limit holds them like any agent's answer. The run that works a task shares the task's
id, so each note names its task (``task_id``, read only) and the page can open it. A note is
information only: nothing reads it to start work.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

import asyncpg
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agentzaaheen.core.store.db import Scoped, require_aware

MAX_MESSAGE_CHARS = 1000
MAX_REPORT_CHARS = 4000  # the morning email report's own limit (migration 0052): only that author
MAX_READ = 50  # newest messages one read returns at most
THREAD_TURNS = 10  # messages a thread holds before it closes to agents (the database's own number)
# A person's message: ``user:<uuid>`` (ADR-042), or ``user:chairman`` on messages kept before people had
# ids (read and shown for good, never written again).
PERSON_AUTHOR = r"user:(chairman|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
SECRETARY = "system:board-secretary"  # the weekly minutes (slice 3): code, never a model
EMAIL_REPORT = "system:email-report"  # the morning email report (migration 0052): code, never a model
THREAD_CLOSED = "board_thread_open"  # the database's name for "this thread is closed"
LEGACY_PERSON = "user:chairman"  # the owner on messages kept before people had ids
_PERSON = re.compile(rf"^{PERSON_AUTHOR}$")


def by_person(author: str) -> bool:
    """Whether a message was written by a person: ``user:<uuid>``, or ``user:chairman`` from before."""
    return _PERSON.fullmatch(author) is not None


class BoardKind(StrEnum):
    """What a message is: never an order (ADR-038)."""

    REQUEST = "request"
    DISCUSSION = "discussion"


class BoardChannel(StrEnum):
    """Where a message sits in its workspace (ADR-038; the database lists the same names)."""

    PROJECT = "project"  # every agent of the project
    HELP = "help"  # any agent asks; the right one answers
    BOARD = "board"  # heads and the Board: never customer-side
    TEAM_ENGINEERING = "team-engineering"
    TEAM_PRODUCT = "team-product"
    TEAM_GROWTH = "team-growth"
    TEAM_CUSTOMERS = "team-customers"
    TEAM_FINANCE = "team-finance"
    TEAM_AUDIT = "team-audit"
    TEAM_OFFICE = "team-office"


class BoardMessage(BaseModel):
    """One message on a workspace's board.

    ``thread_closed`` is only known when read from the store (``None`` before a message is kept).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    tenant_id: UUID
    project_id: UUID
    author: str = Field(
        pattern=rf"^(agent:[0-9a-f-]{{36}}|{PERSON_AUTHOR}|system:board-secretary|system:email-report)$"
    )
    role: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    run_id: UUID | None = None
    kind: BoardKind
    body: str = Field(min_length=1, max_length=MAX_REPORT_CHARS)  # 1000 unless the email report
    posted_at: datetime
    channel: BoardChannel = BoardChannel.PROJECT
    thread_id: UUID | None = None  # the thread's first message; ``None`` (or its own id): it starts one
    customer_side: bool = False
    thread_closed: bool | None = None
    task_id: UUID | None = None  # read only: the task whose run wrote it (ADR-049), when there is one

    @field_validator("posted_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        require_aware(value)
        return value

    @model_validator(mode="after")
    def _board_not_customer_side(self) -> Self:
        if self.channel is BoardChannel.BOARD and self.customer_side:
            raise ValueError("the board channel never holds customer-side words")
        return self

    @model_validator(mode="after")
    def _secretary_writes_minutes(self) -> Self:
        if self.author == SECRETARY and (
            self.channel is not BoardChannel.BOARD
            or self.is_answer
            or self.customer_side
            or self.kind is not BoardKind.DISCUSSION
            or self.role is not None
            or self.run_id is not None
        ):
            raise ValueError("the Board Secretary only starts the minutes' conversation in board")
        return self

    @model_validator(mode="after")
    def _body_fits(self) -> Self:
        if self.author != EMAIL_REPORT and len(self.body) > MAX_MESSAGE_CHARS:
            raise ValueError(f"a message holds at most {MAX_MESSAGE_CHARS} characters")
        return self

    @model_validator(mode="after")
    def _email_report_shape(self) -> Self:
        if self.author == EMAIL_REPORT and (
            self.channel is not BoardChannel.TEAM_CUSTOMERS
            or self.is_answer
            or not self.customer_side
            or self.kind is not BoardKind.DISCUSSION
            or self.role is not None
            or self.run_id is not None
        ):
            raise ValueError("the email report only starts a customer-side conversation in team-customers")
        return self

    @property
    def thread(self) -> UUID:
        """The thread this message belongs to (its own id when it starts one)."""
        return self.thread_id or self.id

    @property
    def is_answer(self) -> bool:
        """Whether it answers a thread rather than starting one."""
        return self.thread != self.id


INSERT_MESSAGE = """
INSERT INTO agentzaaheen.board_messages
    (id, tenant_id, project_id, author, role, run_id, kind, body, posted_at, channel, thread_id,
    customer_side)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
"""
_COLUMNS = """
SELECT id, tenant_id, project_id, author, role, run_id, kind, body, posted_at, channel, thread_id,
    customer_side,
    agentzaaheen.board_thread_closed(tenant_id, project_id, thread_id, COALESCE($3::timestamptz, now()))
        AS thread_closed,
    (SELECT t.task_id FROM agentzaaheen.agent_tasks t
        WHERE t.tenant_id = m.tenant_id AND t.project_id = m.project_id AND t.task_id = m.run_id) AS task_id
FROM agentzaaheen.board_messages m
"""
_NEWEST = _COLUMNS + "WHERE tenant_id = $1 AND project_id = $2 ORDER BY seq DESC LIMIT $4"
_ONE = _COLUMNS + "WHERE tenant_id = $1 AND project_id = $2 AND id = $4"
# The morning email reports only, newest first (the Email tab's date picker reads them by day).
_EMAIL_REPORTS = (
    _COLUMNS
    + "WHERE tenant_id = $1 AND project_id = $2 AND author = 'system:email-report' ORDER BY seq DESC LIMIT $4"
)
# What runs read: never the email report (it is for people, and it holds outsiders' words).
_READABLE = (
    _COLUMNS
    + "WHERE tenant_id = $1 AND project_id = $2 AND channel = ANY($5::text[]) AND (NOT customer_side"
    + " OR ($6 AND ($7::text[] IS NULL OR author LIKE 'user:%'"
    + " OR (role = ANY($7::text[]) AND (channel <> 'project' OR kind = 'request')))))"
    + " AND author <> 'system:email-report' ORDER BY seq DESC LIMIT $4"
)

# A task's notes (ADR-049): whether its later note was kept, and whether any of them is customer side.
_RUN_NOTES = """
SELECT COALESCE(bool_or(id <> thread_id) AND NOT bool_or(customer_side), false) AS clean
FROM agentzaaheen.board_messages
WHERE tenant_id = $1 AND project_id = $2 AND run_id = $3 AND author LIKE 'agent:%'
"""


class BoardWeek(BaseModel):
    """A workspace's board over a week, in counts only (the minutes and the email reports not counted).

    ``board_notes`` counts the agents' notes in ``board`` by role (the heads' reports). Answers to
    earlier minutes are the heads' reports, so they count like any message; only the minutes do not.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    messages: int = Field(ge=0)
    conversations: int = Field(ge=0)  # with a message in the week
    started: int = Field(ge=0)
    waiting: int = Field(ge=0)  # requests started in the week that nobody has answered yet
    full: int = Field(ge=0)  # conversations that reached the turn limit
    customer_side: int = Field(ge=0)  # conversations kept from Claude roles
    chairman: int = Field(ge=0)  # the Chairman's own messages
    board_notes: dict[str, int] = Field(default_factory=dict)


_WEEK = """
WITH week AS (
    SELECT id, thread_id, author, role, kind, channel, customer_side FROM agentzaaheen.board_messages
    WHERE tenant_id = $1 AND project_id = $2 AND posted_at >= $3 AND posted_at < $4
        AND author NOT IN ('system:board-secretary', 'system:email-report')
), threads AS (SELECT DISTINCT thread_id FROM week)
SELECT
    (SELECT count(*) FROM week) AS messages,
    (SELECT count(*) FROM threads) AS conversations,
    (SELECT count(*) FROM week WHERE id = thread_id) AS started,
    (SELECT count(*) FROM week w WHERE w.id = w.thread_id AND w.kind = 'request' AND NOT EXISTS (
        SELECT 1 FROM agentzaaheen.board_messages a
        WHERE a.tenant_id = $1 AND a.project_id = $2 AND a.thread_id = w.id AND a.id <> w.id
            AND a.posted_at < $4)) AS waiting,
    (SELECT count(*) FROM threads t WHERE (
        SELECT count(*) FROM agentzaaheen.board_messages m
        WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.thread_id = t.thread_id AND m.posted_at < $4
    ) >= $5) AS full,
    (SELECT count(DISTINCT thread_id) FROM week WHERE customer_side) AS customer_side,
    (SELECT count(*) FROM week WHERE author LIKE 'user:%') AS chairman,
    (SELECT COALESCE(jsonb_object_agg(role, n), '{}'::jsonb) FROM (
        SELECT role, count(*) AS n FROM week WHERE channel = 'board' AND author LIKE 'agent:%'
        GROUP BY role) notes) AS board_notes
"""
_MINUTES_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended($1 || ':minutes', 30))"
_MINUTES_SINCE = """
SELECT EXISTS (SELECT 1 FROM agentzaaheen.board_messages
    WHERE tenant_id = $1 AND project_id = $2 AND author = 'system:board-secretary' AND posted_at >= $3)
"""
_SAVEPOINT = "SAVEPOINT work_note"
_BACK_TO_SAVEPOINT = "ROLLBACK TO SAVEPOINT work_note"
_REPORT_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended($1 || ':email-report', 52))"
_REPORT_SINCE = """
SELECT EXISTS (SELECT 1 FROM agentzaaheen.board_messages
    WHERE tenant_id = $1 AND project_id = $2 AND author = 'system:email-report' AND posted_at >= $3)
"""
_LAST_REPORT = """
SELECT max(posted_at) FROM agentzaaheen.board_messages
WHERE tenant_id = $1 AND project_id = $2 AND author = 'system:email-report' AND posted_at < $3
"""


def message_values(message: BoardMessage) -> tuple[object, ...]:
    """The insert's values, in :data:`INSERT_MESSAGE`'s order."""
    return (
        message.id,
        message.tenant_id,
        message.project_id,
        message.author,
        message.role,
        message.run_id,
        message.kind.value,
        message.body,
        message.posted_at,
        message.channel.value,
        message.thread,
        message.customer_side,
    )


class Board:
    """The message board of the handle's one workspace."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def newest(self, limit: int = 10, *, now: datetime | None = None) -> list[BoardMessage]:
        """Every channel's newest messages, newest first (at most :data:`MAX_READ`): the Board's view.

        ``now`` decides which threads are closed (default: the database's clock).
        """
        _check_limit(limit)
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_NEWEST, *self._key, now, limit)
        return [BoardMessage.model_validate(dict(row)) for row in rows]

    async def email_reports(self, limit: int = MAX_READ) -> list[BoardMessage]:
        """The newest morning email reports only, newest first (at most :data:`MAX_READ`, one a day)."""
        _check_limit(limit)
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_EMAIL_REPORTS, *self._key, None, limit)
        return [BoardMessage.model_validate(dict(row)) for row in rows]

    async def get(self, message_id: UUID, *, now: datetime) -> BoardMessage | None:
        """One message of this workspace (and whether its thread is closed at ``now``), or ``None``."""
        require_aware(now)
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_ONE, *self._key, now, message_id)
        return None if row is None else BoardMessage.model_validate(dict(row))

    async def run_customer_side(self, run_id: UUID) -> bool:
        """Whether what a task's run wrote may hold customer words, judged by its notes (ADR-049 slice b).

        ``False`` only when its finished note was kept (it answers the started one) and no note of the run
        is customer side; anything else (a note held back, none kept) counts as customer side.
        """
        async with self._scope.connection() as conn:
            clean = await conn.fetchval(_RUN_NOTES, *self._key, run_id)
        return clean is not True

    async def add(self, message: BoardMessage) -> None:
        """Keep a person's own message (F14 slice 2b); agents' messages come with their run's end."""
        if not by_person(message.author) or message.author == LEGACY_PERSON or message.run_id is not None:
            raise ValueError("only a person's own messages are kept here")
        if (message.tenant_id, message.project_id) != self._key:
            raise ValueError("a message belongs to the handle's own workspace")
        async with self._scope.write("a message on the board") as conn:
            await conn.execute(INSERT_MESSAGE, *message_values(message))

    async def add_work_note(self, message: BoardMessage) -> bool:
        """Keep an agent's note about its task (ADR-049); ``False`` when its conversation is closed.

        Written by the runner only, after the leak check. The database's turn limit decides an answer
        like any agent's: a closed conversation refuses it, and nothing else of the task changes. A note
        that is here already (the same id) is kept as it is.
        """
        if not message.author.startswith("agent:") or message.run_id is None or message.role is None:
            raise ValueError("only an agent's own note about its task is kept here")
        if (message.tenant_id, message.project_id) != self._key:
            raise ValueError("a message belongs to the handle's own workspace")
        async with self._scope.write("an agent's note about its task") as conn:
            await conn.execute(_SAVEPOINT)  # a closed conversation drops only this note
            try:
                await conn.execute(INSERT_MESSAGE, *message_values(message))
            except asyncpg.UniqueViolationError:
                await conn.execute(_BACK_TO_SAVEPOINT)
            except asyncpg.CheckViolationError as exc:
                if exc.constraint_name != THREAD_CLOSED:
                    raise
                await conn.execute(_BACK_TO_SAVEPOINT)
                return False
        return True

    async def add_minutes(self, message: BoardMessage, *, since: datetime) -> bool:
        """Keep the Board Secretary's minutes unless some were kept since ``since``; ``False`` if so.

        The check and the write share one transaction under a per-workspace lock, so two writers
        (the morning job and "make now" at once) can never both write the week's minutes.
        """
        if message.author != SECRETARY:
            raise ValueError("only the Board Secretary's minutes are kept here")
        if (message.tenant_id, message.project_id) != self._key:
            raise ValueError("a message belongs to the handle's own workspace")
        require_aware(since)
        async with self._scope.write("the board's weekly minutes") as conn:
            await conn.execute(_MINUTES_LOCK, str(message.project_id))
            if await conn.fetchval(_MINUTES_SINCE, *self._key, since):
                return False
            await conn.execute(INSERT_MESSAGE, *message_values(message))
        return True

    async def add_email_report(self, message: BoardMessage, *, since: datetime) -> bool:
        """Keep the morning email report unless one was kept since ``since``; ``False`` if so.

        Like the minutes: the check and the write share one transaction under a per-workspace lock,
        so the morning job and "make now" at once never write the day's report twice.
        """
        if message.author != EMAIL_REPORT:
            raise ValueError("only the email report is kept here")
        if (message.tenant_id, message.project_id) != self._key:
            raise ValueError("a message belongs to the handle's own workspace")
        require_aware(since)
        async with self._scope.write("the morning email report") as conn:
            await conn.execute(_REPORT_LOCK, str(message.project_id))
            if await conn.fetchval(_REPORT_SINCE, *self._key, since):
                return False
            await conn.execute(INSERT_MESSAGE, *message_values(message))
        return True

    async def last_email_report(self, before: datetime) -> datetime | None:
        """When the newest email report kept before ``before`` was written, or ``None`` (none yet)."""
        require_aware(before)
        async with self._scope.connection() as conn:
            found: datetime | None = await conn.fetchval(_LAST_REPORT, *self._key, before)
        return found

    async def week(self, since: datetime, until: datetime) -> BoardWeek:
        """The board from ``since`` to ``until``, in counts (the Secretary's own minutes left out)."""
        require_aware(since)
        require_aware(until)
        if until <= since:
            raise ValueError("a week ends after it starts")
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_WEEK, *self._key, since, until, THREAD_TURNS)
        found = dict(row) if row is not None else {}
        notes = found.get("board_notes") or "{}"
        found["board_notes"] = json.loads(notes) if isinstance(notes, str) else notes
        return BoardWeek.model_validate(found)

    async def readable(
        self,
        channels: Collection[BoardChannel],
        *,
        customer_side: bool,
        told_by: Collection[str] | None = None,
        now: datetime,
        limit: int = 10,
    ) -> list[BoardMessage]:
        """The newest messages of ``channels``, newest first; customer-side ones only if ``customer_side``.

        ``told_by``: of the customer-side ones, only people's and what these roles ask the team (not their
        "started" and "finished" notes in the project's channel); ``None``: anyone's.
        """
        _check_limit(limit)
        require_aware(now)
        names = sorted(c.value for c in channels)
        if not names:
            return []
        async with self._scope.connection() as conn:
            rows = await conn.fetch(
                _READABLE,
                *self._key,
                now,
                limit,
                names,
                customer_side,
                None if told_by is None else sorted(told_by),
            )
        return [BoardMessage.model_validate(dict(row)) for row in rows]


def _check_limit(limit: int) -> None:
    if not 1 <= limit <= MAX_READ:
        raise ValueError(f"read 1 to {MAX_READ} messages")
