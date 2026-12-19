"""The knowledge bank's passages: per workspace (migration 0020) and the Board's own (0026); ADR-037.

A document is kept as passages under its path and git blob id. When the file
changes, all its passages are replaced in one transaction; when it leaves the
list, they go. Search is Postgres full-text search over each passage's
``words``: any of the question's words may match (an "or" search, ranked by
how well each passage matches), because a question names a few words and a
passage rarely holds all of them; a heading's words count more, and a word
found in most of a project's passages is left out (it tells them apart too
little). A question with no telling words at all ("what is this for?") is
answered from the ``overview`` document (the project's first listed one): its
first real passage comes first. Only passages that match are found: nothing is
added to make up the number, so a request to act ("switch the agent off") or a
question about counts finds none, and no unrelated passage is sent with it.

Our own documents (``company``, F12 slice 2) are kept and searched the same way in
``company_pieces``, at tenant level: :class:`CompanyRows`. The database shows them only to
work with no workspace set (the Board's), so no project's chat or agent can find them.

Meaning search (F12 slice 3): a passage may also be kept with its meaning (numbers from
the embedding model on our own server) and that model's name. Given the question's own
meaning, the passages that mean the most alike are found too, and the two lists are
blended: meaning leads (it counts twice), and a passage both find rises. Only meanings
within :data:`MAX_DISTANCE` of the question's count: the nearest passage of all is not
sent when it is still far away. Measured on the
Board's 25 test questions: 19 found against 12 by words alone, and every project question
still found (11/11). Without a meaning (the model unreachable) search is by words, as before.

Of everything found, one document gives at most :data:`PER_DOCUMENT` of the passages shown
while another document still has a match waiting (:func:`varied`): one long document no longer
fills every place. Re-checked 19 Dec 2026 with a sweep of the blend (meaning's weight 1 to 3,
rank fusion's k 1 to 60): none was better on both the Board's questions and the held-back ones,
so the blend is unchanged; only the pool each search offers grew, so the next documents are there.

Each meaning is kept with its label, ``<model>@<size>`` (ADR-046 slice 5), and search compares only
meanings with the label asked, so two models' numbers are never mixed. When the meaning model changes,
:meth:`_Rows.remean` gives a document's passages new meanings without reading the document again: its
passages are read back (:meth:`_Rows.passages`), read for meaning, and swapped in one transaction, only
if the document has not changed meanwhile. Until then the old passages stay, found by their words.

Log lines name only the kind of record and counts, never the text.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import asyncpg

from agentzaaheen.core.store.db import Scoped, require_aware, written
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode

PRODUCTS = "products"
COMPANY = "company"
MAX_RESULTS = 8
SMALL = 8  # with fewer passages than this, every word of a question counts
SHOWN = 3  # passages a chat question gets: ~525 tokens, about 20 s on the server's CPU model
# Passages each search offers to the blend: twice what may be shown, so that when one document holds
# many of the best matches (PER_DOCUMENT) the next documents' matches are there to take their turn.
POOL = 2 * MAX_RESULTS
MEANING_WEIGHT = 2.0  # meaning leads the blend (measured 3 Dec 2026: see the module notes)
WORD_WEIGHT = 1.0
# Passages one document may hold among those shown before every other match has had a turn: three
# passages of one long document crowded out another document holding the answer. Measured 19 Dec 2026
# (the Board's 25 test questions and 15 held back, EmbeddingGemma): two a document found the most;
# one a document cut a second passage of the right document as often as it let another in.
PER_DOCUMENT = 2
STEEP = 1  # how much more a list's first place counts than its next (rank fusion's k: small = steep)
# How far (cosine distance, 0 = the same way, 1 = unrelated) a passage's meaning may be from the question's
# and still be sent. Measured on our server (17 Dec 2026, EmbeddingGemma over our own documents, the Board's
# 25 test questions): the passage that answers a question sits 0.40 to 0.71 from it (median about 0.57).
# A request to act or a question about counts, which needs no document, finds its nearest passage at 0.39
# to 0.64: our documents talk about agents and projects all the time, so meaning alone cannot tell the two
# apart. The limit therefore only drops what is truly far off (0.72 keeps every answer measured); dropping
# the "openings" top-up and the documents' size cap (``api.knowledge.MAX_DOCUMENT_CHARS``) keep the rest
# small. Re-measure before changing it: the answers' distances, not a model card's example.
MAX_DISTANCE = 0.72
# Whether a question has no telling words at all ("what is this for?"): only the overview can answer it.
_VAGUE = "SELECT numnode(plainto_tsquery('english', $1)) = 0"

_KNOWN = """
SELECT source, blob_sha FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND position = 0
"""
# Documents with a passage that has no meaning from model ``$4`` (read before meaning search, or while
# the model could not be reached, or by another model).
_UNMEANT = """
SELECT DISTINCT source FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND meaning_by IS DISTINCT FROM $4
"""
# Documents with a passage that has no meaning at all (read while the model could not be reached).
_UNREAD = """
SELECT DISTINCT source FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND meaning_by IS NULL
"""
# How many passages have a meaning from model ``$4``, of how many.
_TALLY = """
SELECT count(*) FILTER (WHERE meaning_by = $4) AS meant, count(*) AS total FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3
"""
# One document's passages, in order, to be read for meaning again.
_PASSAGES = """
SELECT blob_sha, position, title, body, read_at FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND source = $4
ORDER BY position
"""
# One document's passages taken out to be put back with new meanings, only as read from blob ``$5``.
_TAKE = """
DELETE FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND source = $4 AND blob_sha = $5
RETURNING position, title, body, read_at
"""
_DROP = """
DELETE FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND source = $4
"""
# A passage's meaning comes as pgvector text (or null), with the model's name only beside a meaning.
_ADD = """
INSERT INTO agentzaaheen.knowledge_pieces
    (tenant_id, project_id, section, source, blob_sha, position, title, body, read_at, meaning, meaning_by)
SELECT $1, $2, $3, $4, $5, p.position - 1, p.title, p.body, $8, p.meaning::public.vector,
    CASE WHEN p.meaning IS NULL THEN NULL ELSE $10::text END
FROM unnest($6::text[], $7::text[], $9::text[]) WITH ORDINALITY AS p(title, body, meaning, position)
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
# The passages whose meaning (from model ``$5``) points most nearly the way of the question's (``$4``),
# only those no further from it than ``$7`` (cosine distance: :data:`MAX_DISTANCE`).
_MEANING = """
SELECT source, position, title, body, read_at, 0.0::real AS rank FROM agentzaaheen.knowledge_pieces
WHERE tenant_id = $1 AND project_id = $2 AND section = $3 AND meaning_by = $5
    AND meaning OPERATOR(public.<=>) $4::public.vector <= $7
ORDER BY meaning OPERATOR(public.<=>) $4::public.vector, source, position
LIMIT $6
"""


# The same queries over our own documents (``company_pieces``, tenant level). The key keeps three
# arguments so every query lines up with the one above: ``$2`` is always null (there is no workspace).
# A test checks each matches its workspace twin, word for word, apart from the table and that key.
_BOARD_KNOWN = """
SELECT source, blob_sha FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND position = 0
"""
_BOARD_UNMEANT = """
SELECT DISTINCT source FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND meaning_by IS DISTINCT FROM $4
"""
_BOARD_UNREAD = """
SELECT DISTINCT source FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND meaning_by IS NULL
"""
_BOARD_TALLY = """
SELECT count(*) FILTER (WHERE meaning_by = $4) AS meant, count(*) AS total FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3
"""
_BOARD_PASSAGES = """
SELECT blob_sha, position, title, body, read_at FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND source = $4
ORDER BY position
"""
_BOARD_TAKE = """
DELETE FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND source = $4 AND blob_sha = $5
RETURNING position, title, body, read_at
"""
_BOARD_DROP = """
DELETE FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND source = $4
"""
_BOARD_ADD = """
INSERT INTO agentzaaheen.company_pieces
    (tenant_id, section, source, blob_sha, position, title, body, read_at, meaning, meaning_by)
SELECT $1, $3, $4, $5, p.position - 1, p.title, p.body, $8, p.meaning::public.vector,
    CASE WHEN p.meaning IS NULL THEN NULL ELSE $10::text END
FROM unnest($6::text[], $7::text[], $9::text[]) WITH ORDINALITY AS p(title, body, meaning, position)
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
_BOARD_MEANING = """
SELECT source, position, title, body, read_at, 0.0::real AS rank FROM agentzaaheen.company_pieces
WHERE tenant_id = $1 AND $2::uuid IS NULL AND section = $3 AND meaning_by = $5
    AND meaning OPERATOR(public.<=>) $4::public.vector <= $7
ORDER BY meaning OPERATOR(public.<=>) $4::public.vector, source, position
LIMIT $6
"""


@dataclass(frozen=True)
class _Queries:
    """One section's queries; each takes the key (tenant, workspace or null, section) first."""

    known: str
    drop: str
    add: str
    search: str
    overview: str
    meaning: str
    unmeant: str
    unread: str
    tally: str
    passages: str
    take: str


_WORKSPACE = _Queries(
    _KNOWN, _DROP, _ADD, _SEARCH, _OVERVIEW, _MEANING, _UNMEANT, _UNREAD, _TALLY, _PASSAGES, _TAKE
)
_BOARD = _Queries(
    _BOARD_KNOWN,
    _BOARD_DROP,
    _BOARD_ADD,
    _BOARD_SEARCH,
    _BOARD_OVERVIEW,
    _BOARD_MEANING,
    _BOARD_UNMEANT,
    _BOARD_UNREAD,
    _BOARD_TALLY,
    _BOARD_PASSAGES,
    _BOARD_TAKE,
)


@dataclass(frozen=True)
class Passage:
    """One passage found: the document it came from, where in it, its words, and when it was read."""

    source: str
    position: int
    title: str
    body: str
    read_at: datetime


@dataclass(frozen=True)
class Kept:
    """One document's passages as kept: the blob they were read from, and each (title, body) in order."""

    source: str
    blob_sha: str
    pieces: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Tally:
    """How many passages have a meaning with one label (``meant``), of how many there are (``total``)."""

    meant: int
    total: int


class _ChangedError(Exception):
    """Raised inside a transaction to undo a swap whose document changed while it was being read."""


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

    async def unmeant(self, meant_by: str) -> set[str]:
        """The kept documents with a passage that has no meaning from the model ``meant_by``."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(self._sql.unmeant, *self._key, meant_by)
        return {row["source"] for row in rows}

    async def unread(self) -> set[str]:
        """The kept documents with a passage that has no meaning at all (read while the model was down)."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(self._sql.unread, *self._key)
        return {row["source"] for row in rows}

    async def tally(self, meant_by: str) -> Tally:
        """How many passages have a meaning from the model ``meant_by``, of how many."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(self._sql.tally, *self._key, meant_by)
        return Tally(0, 0) if row is None else Tally(meant=row["meant"], total=row["total"])

    async def passages(self, source: str) -> Kept | None:
        """``source``'s passages as kept, or ``None`` when it has none (or they are not from one read)."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(self._sql.passages, *self._key, source)
        if not rows or len({row["blob_sha"] for row in rows}) != 1:
            return None
        return Kept(source, rows[0]["blob_sha"], tuple((row["title"], row["body"]) for row in rows))

    async def remean(self, kept: Kept, meanings: Sequence[Sequence[float]], meant_by: str) -> bool:
        """Swap ``kept``'s passages for the same ones with ``meanings`` from ``meant_by``, in one transaction.

        Only while the document is exactly as read (the same blob, the same passages in the same order,
        read at one time); otherwise nothing changes and the answer is ``False`` (it was read again or
        removed meanwhile). The passages keep when they were read. Rows are only deleted and added.
        """
        if not kept.pieces or len(meanings) != len(kept.pieces):
            raise ValueError("one meaning per passage")
        meant = [vector_text(m) for m in meanings]
        titles = [title for title, _ in kept.pieces]
        bodies = [body for _, body in kept.pieces]
        expected = [(at, title, body) for at, (title, body) in enumerate(kept.pieces)]
        try:
            async with self._scope.write("a document's meanings") as conn:
                taken = await conn.fetch(self._sql.take, *self._key, kept.source, kept.blob_sha)
                found = sorted((row["position"], row["title"], row["body"]) for row in taken)
                if found != expected or len({row["read_at"] for row in taken}) != 1:
                    raise _ChangedError
                read_at = taken[0]["read_at"]
                await conn.execute(
                    self._sql.add, *self._key, kept.source, kept.blob_sha, titles, bodies, read_at, meant,
                    meant_by,
                )  # fmt: skip
        except _ChangedError:
            return False
        return True

    async def replace(  # noqa: PLR0913  # the document, its passages, when, and their meanings
        self,
        source: str,
        blob_sha: str,
        pieces: Sequence[tuple[str, str]],
        *,
        at: datetime,
        meanings: Sequence[Sequence[float]] | None = None,
        meant_by: str | None = None,
    ) -> None:
        """Keep ``pieces`` (title, body) as ``source``'s passages, in place of any before; none drops it.

        ``meanings`` (one per passage, made by the model ``meant_by``) are kept with them; without
        them the passages have none and are found by their words only.
        """
        require_aware(at)
        if meanings is not None and (meant_by is None or len(meanings) != len(pieces)):
            raise ValueError("one meaning per passage, with the name of the model that made them")
        titles = [title for title, _ in pieces]
        bodies = [body for _, body in pieces]
        meant = [None] * len(pieces) if meanings is None else [vector_text(m) for m in meanings]
        async with self._scope.write("a document's passages") as conn:
            await conn.execute(self._sql.drop, *self._key, source)
            if pieces:
                await conn.execute(
                    self._sql.add, *self._key, source, blob_sha, titles, bodies, at, meant, meant_by
                )

    async def drop(self, sources: Sequence[str]) -> int:
        """Remove the passages of each document in ``sources``; how many documents had any."""
        gone = 0
        async with self._scope.write("documents removed") as conn:
            for source in sources:
                status = await conn.execute(self._sql.drop, *self._key, source)
                gone += status != "DELETE 0"
            written(gone or None)
        return gone

    async def search(  # the question, how many, the overview, and its meaning
        self,
        question: str,
        limit: int = SHOWN,
        *,
        overview: str | None = None,
        meaning: Sequence[float] | None = None,
        meant_by: str | None = None,
    ) -> list[Passage]:
        """The passages that match ``question``, best first; none when nothing really matches.

        A question with no telling words ("what is this for?") is an overview question: the ``overview``
        document's first real passage leads. Any other question gets only its matches: a passage
        sharing a telling word, or, with the question's ``meaning`` (made by the model ``meant_by``),
        one whose meaning is within :data:`MAX_DISTANCE`; the two are blended (:func:`blend`). Nothing
        is added to make up the number: a request to act or a question about counts finds nothing,
        and the chat sends no documents with it.
        """
        limit = max(1, min(limit, MAX_RESULTS))
        asked = question[:2000]
        async with self._scope.connection() as conn:
            sql = self._sql
            first = None
            if overview is not None and await conn.fetchval(_VAGUE, asked):
                first = await conn.fetchrow(sql.overview, *self._key, overview)
            found = [] if first is None else [_passage(first)]
            if meaning is None or meant_by is None:
                # A pool, not just the number shown, so other documents' matches can take their turn.
                hits = await conn.fetch(sql.search, *self._key, asked, POOL, SMALL)
            else:
                worded = await conn.fetch(sql.search, *self._key, asked, POOL, SMALL)
                near = await conn.fetch(
                    sql.meaning, *self._key, vector_text(meaning), meant_by, POOL, MAX_DISTANCE
                )
                hits = blend(near, worded)
            for row in varied(hits):
                _add(found, row, limit)
        return found


Shelf = _Rows
"""Either kind of passages (a workspace's or the Board's): what the re-reading job works through."""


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


class Row(Protocol):
    """A found passage's row (an ``asyncpg.Record``, or a plain dict in tests)."""

    def __getitem__(self, key: str, /) -> Any:  # noqa: ANN401  # a column's value
        """The value of column ``key``."""
        ...


def blend[R: Row](near: Sequence[R], worded: Sequence[R]) -> list[R]:
    """Meaning matches and word matches as one list: weighted reciprocal rank fusion.

    Each passage scores ``weight / (STEEP + place)`` in each list it is in (place 1 is first);
    meaning counts twice. So the closest meaning leads, a passage both lists find rises, and
    a strong word match can still come before a weak meaning match. Ties keep meaning's order.
    """
    score: dict[tuple[str, int], float] = {}
    rows: dict[tuple[str, int], R] = {}
    for weight, ranked in ((MEANING_WEIGHT, near), (WORD_WEIGHT, worded)):
        for place, row in enumerate(ranked, start=1):
            key = (row["source"], row["position"])
            score[key] = score.get(key, 0.0) + weight / (STEEP + place)
            rows.setdefault(key, row)
    # A stable sort: equal scores keep the order first seen (meaning's, then words').
    return [rows[key] for key in sorted(rows, key=lambda key: -score[key])]


def varied[R: Row](ranked: Sequence[R]) -> list[R]:
    """``ranked`` with each document's first :data:`PER_DOCUMENT` passages first, in order; then the rest.

    So the passages shown come from as many documents as matched, best first, and a document holds
    more of them only when no other document matched well enough to fill them.
    """
    first: list[R] = []
    later: list[R] = []
    seen: dict[str, int] = {}
    for row in ranked:
        count = seen.get(row["source"], 0)
        (first if count < PER_DOCUMENT else later).append(row)
        seen[row["source"]] = count + 1
    return first + later


def vector_text(meaning: Sequence[float]) -> str:
    """A meaning in pgvector's text form (``[0.1,0.2,...]``); refuses one that is empty or not finite."""
    if not meaning or not all(math.isfinite(n) for n in meaning):
        raise ValueError("a meaning is a list of finite numbers")
    return "[" + ",".join(repr(float(n)) for n in meaning) + "]"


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
