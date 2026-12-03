"""The knowledge bank's passages: per workspace (migration 0020) and the Board's own (0026); ADR-037.

A document is kept as passages under its path and git blob id. When the file
changes, all its passages are replaced in one transaction; when it leaves the
list, they go. Search is Postgres full-text search over each passage's
``words``: any of the question's words may match (an "or" search, ranked by
how well each passage matches), because a question names a few words and a
passage rarely holds all of them; a heading's words count more, and a word
found in most of a project's passages is left out (it tells them apart too
little). With an
``overview`` document (the project's first listed one), its first real
passage always comes first, so even a vague question ("what is this for?")
sees what the product is. Too few hits are topped up with documents' openings.

Our own documents (``company``, F12 slice 2) are kept and searched the same way in
``company_pieces``, at tenant level: :class:`CompanyRows`. The database shows them only to
work with no workspace set (the Board's), so no project's chat or agent can find them.

Log lines name only the kind of record and counts, never the text.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import asyncpg

from agentzaaheen.core.store.db import Scoped, require_aware, written
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode

PRODUCTS = "products"
COMPANY = "company"
MAX_RESULTS = 8
SMALL = 8  # with fewer passages than this, every word of a question counts
SHOWN = 3  # passages a chat question gets: ~525 tokens, about 20 s on the server's CPU model

_KNOWN = """
SELECT source, blob_sha FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND position = 0
"""
_DROP = """
DELETE FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND source = $4
"""
_ADD = """
INSERT INTO agentzaaheen.knowledge_pieces
    (tenant_id, project_id, section, source, blob_sha, position, title, body, read_at)
SELECT $1, $2, $3, $4, $5, p.position - 1, p.title, p.body, $8
FROM unnest($6::text[], $7::text[]) WITH ORDINALITY AS p(title, body, position)
"""
# The question's own stemmed words, joined with "or"; ``simple`` so they are not stemmed twice. A word
# found in more than a quarter of this project's passages ("user" in a brief about users) tells them
# apart too little, so it is left out, unless the project is small or every word is that common.
_SEARCH = """
WITH mine AS (
    SELECT source, position, title, body, read_at, words FROM agentzaaheen.knowledge_pieces
    WHERE tenant_id = $1 AND project_id = $2 AND section = $3
),
total AS (SELECT count(*) AS n FROM mine),
asked AS (SELECT DISTINCT word FROM unnest(tsvector_to_array(to_tsvector('english', $4))) AS word),
spread AS (
    SELECT a.word, (SELECT count(*) FROM mine WHERE mine.words @@ to_tsquery('simple', quote_literal(a.word)))
        AS found_in
    FROM asked a
),
telling AS (
    SELECT word FROM spread, total WHERE total.n < $6 OR found_in * 4 <= total.n
),
kept AS (
    SELECT word FROM telling
    UNION ALL
    SELECT word FROM spread WHERE NOT EXISTS (SELECT 1 FROM telling)
),
q AS (SELECT to_tsquery('simple', COALESCE(string_agg(quote_literal(word), ' | '), '')) AS q FROM kept)
SELECT source, position, title, body, read_at, ts_rank_cd(words, q.q) AS rank
FROM mine, q
WHERE words @@ q.q
ORDER BY rank DESC, source, position
LIMIT $5
"""
# The first passage of the overview document with some words in it (a title line alone is not enough).
_OVERVIEW = """
SELECT source, position, title, body, read_at, 0.0::real AS rank FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND source = $4 AND char_length(body) >= 80
ORDER BY position
LIMIT 1
"""
_OPENINGS = """
SELECT source, position, title, body, read_at, 0.0::real AS rank FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND position = 0
ORDER BY source
LIMIT $4
"""


# The same queries over our own documents (``company_pieces``, tenant level). The key keeps three
# arguments so every query lines up with the one above: ``$2`` is always null (there is no workspace).
# A test checks each matches its workspace twin, word for word, apart from the table and that key.
_BOARD_KNOWN = """
SELECT source, blob_sha FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND position = 0
"""
_BOARD_DROP = """
DELETE FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND source = $4
"""
_BOARD_ADD = """
INSERT INTO agentzaaheen.company_pieces
    (tenant_id, section, source, blob_sha, position, title, body, read_at)
SELECT $1, $3, $4, $5, p.position - 1, p.title, p.body, $8
FROM unnest($6::text[], $7::text[]) WITH ORDINALITY AS p(title, body, position)
WHERE $2::uuid IS NULL
"""
_BOARD_SEARCH = """
WITH mine AS (
    SELECT source, position, title, body, read_at, words FROM agentzaaheen.company_pieces
    WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3
),
total AS (SELECT count(*) AS n FROM mine),
asked AS (SELECT DISTINCT word FROM unnest(tsvector_to_array(to_tsvector('english', $4))) AS word),
spread AS (
    SELECT a.word, (SELECT count(*) FROM mine WHERE mine.words @@ to_tsquery('simple', quote_literal(a.word)))
        AS found_in
    FROM asked a
),
telling AS (
    SELECT word FROM spread, total WHERE total.n < $6 OR found_in * 4 <= total.n
),
kept AS (
    SELECT word FROM telling
    UNION ALL
    SELECT word FROM spread WHERE NOT EXISTS (SELECT 1 FROM telling)
),
q AS (SELECT to_tsquery('simple', COALESCE(string_agg(quote_literal(word), ' | '), '')) AS q FROM kept)
SELECT source, position, title, body, read_at, ts_rank_cd(words, q.q) AS rank
FROM mine, q
WHERE words @@ q.q
ORDER BY rank DESC, source, position
LIMIT $5
"""
_BOARD_OVERVIEW = """
SELECT source, position, title, body, read_at, 0.0::real AS rank FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND source = $4 AND char_length(body) >= 80
ORDER BY position
LIMIT 1
"""
_BOARD_OPENINGS = """
SELECT source, position, title, body, read_at, 0.0::real AS rank FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND position = 0
ORDER BY source
LIMIT $4
"""


@dataclass(frozen=True)
class _Queries:
    """One section's queries; each takes the key (tenant, workspace or null, section) first."""

    known: str
    drop: str
    add: str
    search: str
    overview: str
    openings: str


_WORKSPACE = _Queries(_KNOWN, _DROP, _ADD, _SEARCH, _OVERVIEW, _OPENINGS)
_BOARD = _Queries(_BOARD_KNOWN, _BOARD_DROP, _BOARD_ADD, _BOARD_SEARCH, _BOARD_OVERVIEW, _BOARD_OPENINGS)


@dataclass(frozen=True)
class Passage:
    """One passage found: the document it came from, where in it, its words, and when it was read."""

    source: str
    position: int
    title: str
    body: str
    read_at: datetime


class _Rows:
    """One section's passages: kept, replaced, dropped and searched (the key comes from the handle)."""

    def __init__(self, scope: Scoped, key: tuple[object, object, str], queries: _Queries) -> None:
        self._scope = scope
        self._key = key
        self._sql = queries

    async def known(self) -> dict[str, str]:
        """Each kept document's path and the git blob id it was read from."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(self._sql.known, *self._key)
        return {row["source"]: row["blob_sha"] for row in rows}

    async def replace(
        self, source: str, blob_sha: str, pieces: Sequence[tuple[str, str]], *, at: datetime
    ) -> None:
        """Keep ``pieces`` (title, body) as ``source``'s passages, in place of any before; none drops it."""
        require_aware(at)
        titles = [title for title, _ in pieces]
        bodies = [body for _, body in pieces]
        async with self._scope.write("a document's passages") as conn:
            await conn.execute(self._sql.drop, *self._key, source)
            if pieces:
                await conn.execute(self._sql.add, *self._key, source, blob_sha, titles, bodies, at)

    async def drop(self, sources: Sequence[str]) -> int:
        """Remove the passages of each document in ``sources``; how many documents had any."""
        gone = 0
        async with self._scope.write("documents removed") as conn:
            for source in sources:
                status = await conn.execute(self._sql.drop, *self._key, source)
                gone += status != "DELETE 0"
            written(gone or None)
        return gone

    async def search(
        self, question: str, limit: int = SHOWN, *, overview: str | None = None
    ) -> list[Passage]:
        """The ``overview`` document's first passage, then the best matches for ``question``; topped up."""
        limit = max(1, min(limit, MAX_RESULTS))
        async with self._scope.connection() as conn:
            sql = self._sql
            first = None if overview is None else await conn.fetchrow(sql.overview, *self._key, overview)
            found = [] if first is None else [_passage(first)]
            # One more than needed, in case the overview passage is among the hits.
            for row in await conn.fetch(self._sql.search, *self._key, question[:2000], limit + 1, SMALL):
                _add(found, row, limit)
            for row in await conn.fetch(self._sql.openings, *self._key, limit + 1):
                _add(found, row, limit)
        return found


class KnowledgeRows(_Rows):
    """One workspace's passages in one section (``products``), behind its walls."""

    def __init__(self, scope: Scoped, section: str = PRODUCTS) -> None:
        super().__init__(scope, (scope.tenant_id, scope.require_workspace(), section), _WORKSPACE)


class CompanyRows(_Rows):
    """Our own documents (``company``), for the Board only (F12 slice 2).

    Only a tenant-level handle (no workspace) is accepted; the database shows these rows to no workspace.
    """

    def __init__(self, scope: Scoped) -> None:
        if scope.workspace_id is not None:
            raise StoreError(StoreErrorCode.DENIED, "our own documents are for the Board only")
        super().__init__(scope, (scope.tenant_id, None, COMPANY), _BOARD)


def _add(found: list[Passage], row: asyncpg.Record, limit: int) -> None:
    """Add ``row`` unless there are ``limit`` already or it is there."""
    if len(found) < limit and all((p.source, p.position) != (row["source"], row["position"]) for p in found):
        found.append(_passage(row))


def _passage(row: asyncpg.Record) -> Passage:
    return Passage(
        source=row["source"],
        position=row["position"],
        title=row["title"],
        body=row["body"],
        read_at=row["read_at"],
    )
