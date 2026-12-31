"""One connection pool to Postgres, and the single place database errors are translated.

Every query in the store is a fixed SQL string with ``$n`` parameters; values are
never formatted into SQL. Tables are always schema-qualified (``agentzaaheen.x``) so a
changed ``search_path`` cannot redirect a query. Each borrowed connection is
one client span (no SQL text, no values: ADR-032). Every write goes through
:meth:`Database.write`, which logs one plain-English line naming the kind of
record (our own words, never its contents) and whether it was saved (ADR-034).

Every table holding tenant data sits behind a database wall (row-level
security, ADR-039). Repositories borrow connections through
:meth:`Database.scoped`, which names the tenant (and workspace) for the whole
transaction; a query that names none is refused by Postgres itself.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from contextvars import ContextVar
from datetime import datetime
from uuid import UUID

import asyncpg
from asyncpg.pool import PoolConnectionProxy
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from agentzaaheen.core.sdk import elapsed_ms, get_logger, say, span
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode

type Connection = PoolConnectionProxy[asyncpg.Record]

_UNAVAILABLE_CLASSES = ("08", "28", "53", "57")  # connection, auth, resources, shutdown
_DB = {"db.system.name": "postgresql"}
# ``true``: the setting lasts only until this transaction ends, so it never leaks to the next borrower.
_SET_SCOPE = "SELECT set_config('app.tenant_id', $1, true), set_config('app.workspace_id', $2, true)"
# Set by :func:`written` when the write going on found nothing to change, so its log line says so.
_NOTHING_WRITTEN: ContextVar[bool] = ContextVar("agentzaaheen_store_nothing_written", default=False)


def written(row: object) -> bool:
    """True if a write's ``RETURNING`` gave a row; if not, its log line says nothing needed writing.

    Call it inside the write's ``async with`` block, with what ``fetchval``/``fetchrow`` returned.
    """
    if row is None:
        _NOTHING_WRITTEN.set(True)
    return row is not None


def changed(status: str) -> bool:
    """True if a write's ``execute`` status (``"UPDATE 1"``) counts a row; if not, it logs nothing was needed.

    Call it inside the write's ``async with`` block, with what ``execute`` returned.
    """
    done = status.rsplit(" ", 1)[-1] not in {"0", ""}
    if not done:
        _NOTHING_WRITTEN.set(True)
    return done


class DatabaseSettings(BaseModel):
    """How to reach the database. The DSN holds a password, so it is a ``SecretStr``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dsn: SecretStr
    min_size: int = Field(default=1, ge=0, le=50)
    max_size: int = Field(default=10, ge=1, le=50)
    connect_timeout_s: float = Field(default=10.0, gt=0, le=60)
    command_timeout_s: float = Field(default=10.0, gt=0, le=300)
    read_only: bool = False  # Postgres itself refuses every write on these connections (a tool that reports)


def json_dumps(value: object) -> str:
    """Encode JSON for a ``jsonb`` column. NaN and Infinity are refused (not valid JSON)."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


async def _init_connection(conn: asyncpg.Connection[asyncpg.Record]) -> None:
    await conn.set_type_codec("jsonb", encoder=json_dumps, decoder=json.loads, schema="pg_catalog")


def require_aware(*values: datetime | None) -> None:
    """Refuse naive datetimes: a time without a zone would be stored as a guess."""
    for value in values:
        if value is not None and value.tzinfo is None:
            raise StoreError(StoreErrorCode.NAIVE_TIME, "datetimes must carry a timezone")


def translate(exc: BaseException) -> StoreError | None:  # noqa: PLR0911  # one return per error family
    """Map a driver or network error to a ``StoreError``; ``None`` if it is not a database error."""
    if isinstance(exc, StoreError):
        return exc
    if isinstance(exc, asyncpg.PostgresError):
        state = str(getattr(exc, "sqlstate", "") or "")
        if state == "23505":
            return StoreError(StoreErrorCode.CONFLICT, f"duplicate row (sqlstate {state})")
        if state.startswith(("22", "23")):  # bad value or broken rule: permanent, retrying won't help
            return StoreError(StoreErrorCode.REJECTED, f"row breaks a database rule (sqlstate {state})")
        if state == "42501":
            return StoreError(StoreErrorCode.DENIED, f"not permitted (sqlstate {state})")
        if state.startswith(_UNAVAILABLE_CLASSES):
            return StoreError(StoreErrorCode.UNAVAILABLE, f"database unavailable (sqlstate {state})")
        return StoreError(StoreErrorCode.FAILED, f"database error (sqlstate {state})")
    if isinstance(exc, asyncpg.InternalClientError):
        return StoreError(StoreErrorCode.FAILED, "database driver error")
    if isinstance(exc, (asyncpg.InterfaceError, OSError, TimeoutError)):
        return StoreError(StoreErrorCode.UNAVAILABLE, f"database unreachable ({type(exc).__name__})")
    return None


@asynccontextmanager
async def _translated() -> AsyncIterator[None]:
    try:
        yield
    except BaseException as exc:
        mapped = translate(exc)
        if mapped is None or mapped is exc:
            raise
        # ``from None``: driver messages can quote row values (e.g. a duplicate key), so they stay out.
        raise mapped from None


class Database:
    """A pool of connections. Open with :meth:`open`; always :meth:`close`."""

    def __init__(self, pool: asyncpg.Pool[asyncpg.Record]) -> None:
        self._pool = pool

    @classmethod
    async def open(cls, settings: DatabaseSettings) -> Database:
        """Connect. Raises ``StoreError(UNAVAILABLE)`` if the database cannot be reached."""
        session = {"application_name": "agentzaaheen", "timezone": "UTC"}
        if settings.read_only:
            session["default_transaction_read_only"] = "on"
        async with _translated():
            pool = await asyncpg.create_pool(
                dsn=settings.dsn.get_secret_value(),
                min_size=min(settings.min_size, settings.max_size),
                max_size=settings.max_size,
                timeout=settings.connect_timeout_s,
                command_timeout=settings.command_timeout_s,
                init=_init_connection,
                server_settings=session,
            )
        return cls(pool)

    async def close(self) -> None:
        """Close every connection in the pool."""
        await self._pool.close()

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Connection]:
        """Borrow one connection (autocommit). Database errors leave as ``StoreError``."""
        with span("db connection", kind="client", attributes=_DB):
            async with _translated(), self._pool.acquire() as conn:
                yield conn

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Connection]:
        """Borrow one connection inside a transaction: all of it commits, or none of it."""
        with span("db transaction", kind="client", attributes=_DB):
            async with _translated(), self._pool.acquire() as conn, conn.transaction():
                yield conn

    @asynccontextmanager
    async def write(self, record: str, *, atomic: bool = False) -> AsyncIterator[Connection]:
        """Borrow a connection to save ``record``, and log whether it was saved (ADR-034).

        ``record`` is our own words for the kind of row ("a revenue batch"), never its values.
        ``atomic`` borrows it inside a transaction: all of it commits, or none of it.
        """
        async with _logged(record, self.transaction() if atomic else self.connection()) as conn:
            yield conn

    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> Scoped:
        """Connections that work for one tenant and, if given, one of its workspaces (ADR-039).

        Without ``workspace_id`` only tenant-level tables can be read; project-level
        tables refuse the query.
        """
        return Scoped(self, tenant_id, workspace_id)


class Scoped:
    """One tenant (and maybe one workspace) behind the database walls. Always a transaction.

    It is the handle the repositories are built with: they take the tenant and
    workspace from it, never from their callers' arguments, so code further in
    cannot name another workspace (ADR-039). Only a door (an API route, a job's
    start) makes one for a workspace.
    """

    def __init__(self, db: Database, tenant_id: UUID, workspace_id: UUID | None) -> None:
        self._db = db
        self._tenant_id = tenant_id
        self._workspace_id = workspace_id

    @property
    def tenant_id(self) -> UUID:
        """The tenant every query works for."""
        return self._tenant_id

    @property
    def workspace_id(self) -> UUID | None:
        """The workspace every query works in; ``None`` for tenant-level work only."""
        return self._workspace_id

    def require_workspace(self) -> UUID:
        """The workspace, for a repository of project-level rows; a tenant-only handle is refused."""
        if self._workspace_id is None:
            raise StoreError(StoreErrorCode.DENIED, "this needs a handle for one workspace")
        return self._workspace_id

    def within(self, workspace_id: UUID) -> Scoped:
        """The same tenant, in one of its workspaces (for tenant-wide work, one workspace at a time)."""
        return Scoped(self._db, self._tenant_id, workspace_id)

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Connection]:
        """Borrow one connection inside a transaction that names this tenant and workspace."""
        workspace = "" if self._workspace_id is None else str(self._workspace_id)
        async with self._db.transaction() as conn:
            await conn.execute(_SET_SCOPE, str(self._tenant_id), workspace)
            yield conn

    @asynccontextmanager
    async def write(self, record: str) -> AsyncIterator[Connection]:
        """Like :meth:`Database.write`, inside the walls: all of it commits, or none of it."""
        async with _logged(record, self.connection()) as conn:
            yield conn


@asynccontextmanager
async def _logged(record: str, borrow: AbstractAsyncContextManager[Connection]) -> AsyncIterator[Connection]:
    log, started = get_logger("agentzaaheen.store"), time.monotonic()
    nothing = _NOTHING_WRITTEN.set(False)
    try:
        async with borrow as conn:
            yield conn
    except StoreError as exc:
        say(log, "store_write_failed", record=record, code=exc.code.value)
        raise
    else:
        if _NOTHING_WRITTEN.get():
            say(log, "store_unchanged", record=record, duration_ms=elapsed_ms(started))
        else:
            say(log, "store_saved", record=record, duration_ms=elapsed_ms(started))
    finally:
        _NOTHING_WRITTEN.reset(nothing)
