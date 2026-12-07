"""Folders on the laptop: the picked folders, their word index, unblocked files, what left (migration 0031).

ADR-040 and ADR-SEC-012, F18 slice 1b. Only the Folder Bridge reads files; this
module only keeps what the laptop must remember, in **the laptop's database**:

- :class:`LocalFolders`: a workspace's picked folders (``off``, ``local_only`` or
  ``our_server``; the database refuses Cloud), their newest status (counts only),
  the words of each readable file (a ``tsvector`` without positions), and the
  single files the Chairman unblocked.
- :class:`LeftLaptop`: the append-only record of what about a folder left the laptop
  (slice 3a: each chat passage sent to our server, or stopped by the secret scan).

Log lines name only the kind of record, never a path, a file name or a word.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.db import Scoped, require_aware

FolderSettingName = Literal["off", "local_only", "our_server"]
MAX_INDEXED_CHARS = 200_000  # of one file's text, for its words (a tsvector holds at most 1 MB)
MAX_FOUND = 20  # files one search names at most
MAX_LEFT = 200  # what-left rows one read returns at most


@dataclass(frozen=True)
class HostTie:
    """The private model host an Our server approval was given for: its id and its address's SHA-256 (hex)."""

    host_id: UUID
    url_hash: str


@dataclass(frozen=True)
class FolderRow:
    """One picked folder. ``path`` is its real path (laptop only); ``status`` counts only.

    ``approved_host`` and ``approved_host_hash`` name the private model host an Our server approval was
    given for (0045): both or neither, only on an Our server folder.
    """

    id: UUID
    short_id: str
    path: str
    setting: FolderSettingName
    added_at: datetime
    changed_at: datetime
    signed_at: datetime
    status: dict[str, Any] | None
    indexed_at: datetime | None
    approved_host: UUID | None = None
    approved_host_hash: str | None = None

    @property
    def tie(self) -> HostTie | None:
        """The host this folder's Our server approval names, or ``None``."""
        if self.approved_host is None or self.approved_host_hash is None:
            return None
        return HostTie(self.approved_host, self.approved_host_hash)


@dataclass(frozen=True)
class IndexedFile:
    """One readable file's long name inside its folder, its text (for its words) and size."""

    name: str
    text: str
    size: int


@dataclass(frozen=True)
class LeftRow:
    """One thing about a folder that left the laptop."""

    folder_short_id: str
    kind: str
    destination: str
    why: str
    approved_by: str
    scan: str
    at: datetime


_COLUMNS = (
    "SELECT id, short_id, path, setting, added_at, changed_at, signed_at, status, indexed_at, approved_host, "
    "approved_host_hash FROM agentzaaheen.local_folders WHERE tenant_id = $1 AND project_id = $2"
)
_ALL = _COLUMNS + " ORDER BY added_at, id"
_ONE = _COLUMNS + " AND id = $3"
_ADD = """
INSERT INTO agentzaaheen.local_folders
    (id, tenant_id, project_id, short_id, path, setting, added_at, changed_at, signed_at, approved_host,
     approved_host_hash)
VALUES ($3, $1, $2, $4, $5, $6, $7, $7, $8, $9, $10)
ON CONFLICT DO NOTHING
RETURNING id
"""
_SETTING = """
UPDATE agentzaaheen.local_folders
SET setting = $4, changed_at = $5, signed_at = $6, approved_host = $7, approved_host_hash = $8
WHERE tenant_id = $1 AND project_id = $2 AND id = $3
RETURNING id
"""
_STATUS = """
UPDATE agentzaaheen.local_folders SET status = $4, indexed_at = $5
WHERE tenant_id = $1 AND project_id = $2 AND id = $3
"""
_REMOVE = (
    "DELETE FROM agentzaaheen.local_folders WHERE tenant_id = $1 AND project_id = $2 AND id = $3 RETURNING id"
)
_CLEAR_INDEX = (
    "DELETE FROM agentzaaheen.folder_index WHERE tenant_id = $1 AND project_id = $2 AND folder_id = $3"
)
_INDEX = """
INSERT INTO agentzaaheen.folder_index (tenant_id, project_id, folder_id, name, words, size, indexed_at)
VALUES ($1, $2, $3, $4, strip(to_tsvector('simple', $5)), $6, $7)
"""
_SEARCH = """
SELECT name FROM agentzaaheen.folder_index
WHERE tenant_id = $1 AND project_id = $2 AND folder_id = $3 AND words @@ plainto_tsquery('simple', $4)
ORDER BY ts_rank(words, plainto_tsquery('simple', $4)) DESC, name
LIMIT $5
"""
_INDEXED = """
SELECT count(*) FROM agentzaaheen.folder_index WHERE tenant_id = $1 AND project_id = $2 AND folder_id = $3
"""
# Any of the asked words (OR), best first; a word found in more than a quarter of a big folder's
# files tells little, so it is dropped unless no word is left (as the knowledge bank does, F12).
_SEARCH_ANY = """
WITH mine AS (
    SELECT name, words FROM agentzaaheen.folder_index
    WHERE tenant_id = $1 AND project_id = $2 AND folder_id = $3
),
total AS (SELECT count(*) AS n FROM mine),
spread AS (
    SELECT a.word, (SELECT count(*) FROM mine WHERE mine.words @@ to_tsquery('simple', quote_literal(a.word)))
        AS found_in
    FROM unnest($4::text[]) AS a(word)
),
telling AS (SELECT word FROM spread, total WHERE found_in > 0 AND (total.n < 8 OR found_in * 4 <= total.n)),
kept AS (
    SELECT word FROM telling
    UNION ALL
    SELECT word FROM spread WHERE found_in > 0 AND NOT EXISTS (SELECT 1 FROM telling)
),
q AS (SELECT to_tsquery('simple', COALESCE(string_agg(quote_literal(word), ' | '), '')) AS q FROM kept)
SELECT name FROM mine, q
WHERE words @@ q.q
ORDER BY ts_rank(words, q.q) DESC, name
LIMIT $5
"""
_UNBLOCKED = """
SELECT name FROM agentzaaheen.folder_unblocks WHERE tenant_id = $1 AND project_id = $2 AND folder_id = $3
"""
_UNBLOCK = """
INSERT INTO agentzaaheen.folder_unblocks (tenant_id, project_id, folder_id, name, signed_at)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT DO NOTHING
RETURNING name
"""
_RECORD_LEFT = """
INSERT INTO agentzaaheen.left_laptop
    (id, tenant_id, project_id, folder_short_id, kind, destination, why, approved_by, scan, at)
SELECT gen_random_uuid(), $1, $2, r.short_id, $4, $5, $6, $7, r.scan, $8
FROM unnest($3::text[], $9::text[]) AS r(short_id, scan)
"""
_LEFT = """
SELECT folder_short_id, kind, destination, why, approved_by, scan, at FROM agentzaaheen.left_laptop
WHERE tenant_id = $1 AND project_id = $2 ORDER BY seq DESC LIMIT $3
"""


def _row(found: asyncpg.Record) -> FolderRow:
    return FolderRow(**dict(found.items()))


def _tie(setting: FolderSettingName, tie: HostTie | None) -> tuple[UUID | None, str | None]:
    """The two host columns: the tie on an Our server folder, nothing on any other."""
    if setting != "our_server" or tie is None:
        return None, None
    return tie.host_id, tie.url_hash


class LocalFolders:
    """The picked folders of the handle's one workspace."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def all(self) -> list[FolderRow]:
        """Every picked folder, oldest first."""
        async with self._scope.connection() as conn:
            return [_row(r) for r in await conn.fetch(_ALL, *self._key)]

    async def get(self, folder_id: UUID) -> FolderRow | None:
        """One picked folder of this workspace, or ``None``."""
        async with self._scope.connection() as conn:
            found = await conn.fetchrow(_ONE, *self._key, folder_id)
        return None if found is None else _row(found)

    async def add(  # noqa: PLR0913  # each is a separate field of the row
        self,
        folder_id: UUID,
        *,
        short_id: str,
        path: str,
        setting: FolderSettingName,
        at: datetime,
        signed_at: datetime,
        tie: HostTie | None = None,
    ) -> bool:
        """Keep a newly picked folder; ``False`` if this workspace already has it.

        ``tie`` names the private model host an Our server folder was approved for (never on another).
        """
        require_aware(at)
        require_aware(signed_at)
        host, digest = _tie(setting, tie)
        async with self._scope.write("a picked folder") as conn:
            return (
                await conn.fetchval(
                    _ADD, *self._key, folder_id, short_id, path, setting, at, signed_at, host, digest
                )
            ) is not None

    async def set_setting(  # the folder, its setting, when, the signature, the host
        self,
        folder_id: UUID,
        setting: FolderSettingName,
        *,
        at: datetime,
        signed_at: datetime,
        tie: HostTie | None = None,
    ) -> bool:
        """Change a folder's setting (and the host it is approved for); ``False`` if not this workspace's."""
        require_aware(at)
        require_aware(signed_at)
        host, digest = _tie(setting, tie)
        async with self._scope.write("a folder's setting") as conn:
            return (
                await conn.fetchval(_SETTING, *self._key, folder_id, setting, at, signed_at, host, digest)
            ) is not None

    async def remove(self, folder_id: UUID) -> bool:
        """Forget a folder; ``False`` if it is not this workspace's.

        Its words and unblocked files go with it (the database's ``ON DELETE CASCADE``).
        """
        async with self._scope.write("a removed folder") as conn:
            return (await conn.fetchval(_REMOVE, *self._key, folder_id)) is not None

    async def replace_index(
        self, folder_id: UUID, files: Sequence[IndexedFile], status: dict[str, Any], *, at: datetime
    ) -> None:
        """Replace the folder's words and status in one go (all of it, or none of it)."""
        require_aware(at)
        rows = [
            (*self._key, folder_id, f.name, f.text[:MAX_INDEXED_CHARS].replace("\x00", " "), f.size, at)
            for f in files
        ]
        async with self._scope.write("a folder's word index") as conn:
            await conn.execute(_CLEAR_INDEX, *self._key, folder_id)
            if rows:
                await conn.executemany(_INDEX, rows)
            await conn.execute(_STATUS, *self._key, folder_id, status, at)

    async def indexed(self, folder_id: UUID) -> int:
        """How many files the folder's index holds."""
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_INDEXED, *self._key, folder_id))

    async def search(self, folder_id: UUID, words: Sequence[str], *, limit: int = MAX_FOUND) -> list[str]:
        """The files holding every word, best first (names only: the bridge reads the lines again)."""
        if not 1 <= limit <= MAX_FOUND:
            raise ValueError(f"find 1 to {MAX_FOUND} files")
        if not words:
            return []
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_SEARCH, *self._key, folder_id, " ".join(words), limit)
        return [r["name"] for r in rows]

    async def search_any(self, folder_id: UUID, words: Sequence[str], *, limit: int = MAX_FOUND) -> list[str]:
        """The files holding the most telling of ``words`` (any of them), best first; names only."""
        if not 1 <= limit <= MAX_FOUND:
            raise ValueError(f"find 1 to {MAX_FOUND} files")
        if not words:
            return []
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_SEARCH_ANY, *self._key, folder_id, list(words), limit)
        return [r["name"] for r in rows]

    async def unblocked(self, folder_id: UUID) -> frozenset[str]:
        """The single files the Chairman unblocked in this folder."""
        async with self._scope.connection() as conn:
            return frozenset(r["name"] for r in await conn.fetch(_UNBLOCKED, *self._key, folder_id))

    async def unblock(self, folder_id: UUID, name: str, *, signed_at: datetime) -> bool:
        """Unblock one file (its long name); ``False`` if it already was."""
        require_aware(signed_at)
        async with self._scope.write("an unblocked file") as conn:
            return (await conn.fetchval(_UNBLOCK, *self._key, folder_id, name, signed_at)) is not None


class LeftLaptop:
    """What about the handle's workspace's folders left the laptop (append-only; read here)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def record(  # noqa: PLR0913  # each is a separate field of the record
        self,
        items: Sequence[tuple[str, Literal["clean", "blocked"]]],
        *,
        kind: Literal["passage"],
        destination: Literal["our_server"],
        why: str,
        approved_by: str,
        at: datetime,
    ) -> None:
        """Write one record per ``(folder short id, scan result)``, all in one go (or none of them)."""
        require_aware(at)
        if not items:
            return
        short_ids = [short for short, _ in items]
        scans = [scan for _, scan in items]
        async with self._scope.write("what left this laptop") as conn:
            await conn.execute(
                _RECORD_LEFT, *self._key, short_ids, kind, destination, why, approved_by, at, scans
            )

    async def newest(self, limit: int = 50) -> list[LeftRow]:
        """The newest records first."""
        if not 1 <= limit <= MAX_LEFT:
            raise ValueError(f"read 1 to {MAX_LEFT} records")
        async with self._scope.connection() as conn:
            return [LeftRow(**dict(r)) for r in await conn.fetch(_LEFT, *self._key, limit)]
