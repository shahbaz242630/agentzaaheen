"""Meanings of any size, labelled with their model and size, on a real database (ADR-046 slice 5).

Migration 0050 turns the 768-number columns into plain ``vector`` with a size check, and gives every
meaning kept before its size (``embeddinggemma-300m`` becomes ``embeddinggemma-300m@768``), every
tenant's and workspace's rows, archived ones too, with the walls put back. The database refuses a
label whose size is not its meaning's own. Search never compares two labels (two sizes would not even
compare: pgvector refuses). A document's passages are swapped to a new model only as read, and the
re-reading job moves every passage to the new label.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import asyncpg
import pytest

from agentzaaheen.core.llm_gateway.meaning import Meaning, MeaningModel
from agentzaaheen.core.store import CompanyRows, KnowledgeRows, StoreError, migrate
from agentzaaheen.core.store.migrations import MIGRATIONS
from tests.integration.conftest import (
    OWNER,
    ScratchDb,
    Server,
    add_workspaces,
    connect_as,
    drop_database,
    empty_database,
    open_db,
    run,
)
from tools.dashboard_reembed import Reembed

TENANT = UUID("00000000-0000-4000-8000-0000000050a1")
PROJECT = UUID("00000000-0000-4000-8000-0000000050b1")
NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
SHA_A = "a" * 40
SHA_B = "b" * 40
BEFORE = tuple(m for m in MIGRATIONS if m.version < 50)
GEMMA = "embeddinggemma-300m"
TABLES = ("knowledge_pieces", "company_pieces")


def vector(size: int, lead: float = 1.0) -> str:
    """A meaning in pgvector's text form: ``lead`` first, then a little in every other place."""
    return "[" + ",".join([str(lead)] + ["0.01"] * (size - 1)) + "]"


def _admin_url(server: Server, name: str) -> str:
    parts = urlsplit(server.admin_url)
    return server.url(parts.username or "", parts.password or "", name)


# ---- the migration, on a database already at 0048


def test_every_meaning_kept_before_gets_its_size_and_the_walls_come_back(server: Server) -> None:
    name = empty_database(server)
    url = server.url(OWNER, server.owner_password, name)
    admin = _admin_url(server, name)

    async def body() -> dict[str, Any]:
        async with open_db(url) as db:
            await migrate(db, BEFORE)
        await add_workspaces(url, TENANT, PROJECT)
        conn = await asyncpg.connect(admin)  # as 0027 left them, in a workspace archived since
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.knowledge_pieces (tenant_id, project_id, section, source, blob_sha,"
                " position, title, body, read_at, meaning, meaning_by) VALUES"
                " ($1, $2, 'products', 'README.md', $3, 0, 't', 'b', $4, $5::public.vector, $6),"
                " ($1, $2, 'products', 'README.md', $3, 1, 't', 'c', $4, NULL, NULL)",
                TENANT, PROJECT, SHA_A, NOW, vector(768), GEMMA,
            )  # fmt: skip
            await conn.execute(
                "INSERT INTO agentzaaheen.company_pieces (tenant_id, section, source, blob_sha, position,"
                " title, body, read_at, meaning, meaning_by)"
                " VALUES ($1, 'company', 'docs/a.md', $2, 0, 't', 'b', $3, $4::public.vector, $5)",
                TENANT, SHA_A, NOW, vector(768), GEMMA,
            )  # fmt: skip
            await conn.execute(
                "UPDATE agentzaaheen.workspaces SET state = 'archived', state_changed_by = 'user:chairman',"
                " state_changed_at = $1, step_up_at = $1 WHERE workspace_id = $2",
                NOW,
                PROJECT,
            )
        finally:
            await conn.close()
        async with open_db(url) as db:
            applied = await migrate(db)
            again = await migrate(db)  # nothing left to do: the runner applies each migration once
        conn = await asyncpg.connect(admin)
        try:
            return {
                "applied": applied,
                "again": again,
                "labels": sorted(
                    (r["t"], r["meaning_by"], r["size"])
                    for r in await conn.fetch(
                        "SELECT 'k' AS t, meaning_by, public.vector_dims(meaning) AS size"
                        " FROM agentzaaheen.knowledge_pieces"
                        " UNION ALL SELECT 'c', meaning_by, public.vector_dims(meaning)"
                        " FROM agentzaaheen.company_pieces",
                    )
                    if r["meaning_by"] is not None
                ),
                "unmeant": await conn.fetchval(
                    "SELECT count(*) FROM agentzaaheen.knowledge_pieces"
                    " WHERE meaning IS NULL AND meaning_by IS NULL"
                ),
                "typmods": await conn.fetch(
                    "SELECT a.attrelid::regclass::text AS t, a.atttypmod FROM pg_catalog.pg_attribute a"
                    " WHERE a.attname = 'meaning' AND a.attrelid = ANY($1::regclass[])",
                    [f"agentzaaheen.{t}" for t in TABLES],
                ),
                "walls": await conn.fetch(
                    "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_catalog.pg_class"
                    " WHERE oid = ANY($1::regclass[])",
                    [f"agentzaaheen.{t}" for t in TABLES],
                ),
                "trigger": await conn.fetchval(
                    "SELECT tgenabled::text FROM pg_catalog.pg_trigger"
                    " WHERE tgname = 'knowledge_pieces_workspace_open'"
                ),
                "checks": sorted(
                    r["conname"]
                    for r in await conn.fetch(
                        "SELECT conname FROM pg_catalog.pg_constraint WHERE contype = 'c'"
                        " AND conrelid = ANY($1::regclass[]) AND conname LIKE '%meaning%'",
                        [f"agentzaaheen.{t}" for t in TABLES],
                    )
                ),
            }
        finally:
            await conn.close()

    try:
        found = run(body())
    finally:
        drop_database(server, name)
    assert found["applied"][0] == 50  # 50 first; later migrations may follow
    assert found["again"] == []
    assert found["labels"] == [("c", f"{GEMMA}@768", 768), ("k", f"{GEMMA}@768", 768)]
    assert found["unmeant"] == 1  # a passage without a meaning stays without one
    assert {r["atttypmod"] for r in found["typmods"]} == {-1}  # plain vector: any size
    assert all(r["relrowsecurity"] and r["relforcerowsecurity"] for r in found["walls"])
    assert len(found["walls"]) == 2
    assert found["trigger"] == "O"  # the open-workspace trigger is on again
    assert found["checks"] == sorted(
        f"{t}_{c}" for t in TABLES for c in ("meaning_label", "meaning_pair", "meaning_size")
    )  # 0027's label check (no size) is gone


# ---- what the database refuses


@pytest.mark.parametrize(
    ("size", "label"),
    [
        (4, "model-a@768"),  # a label of another size
        (4, "model-a"),  # no size at all
        (4, "model-a@04"),
        (4, "Model A!@4"),
        (2001, "model-a@2001"),  # over the size limit
        (4, None),  # a meaning without its label
    ],
)
def test_the_database_refuses_a_label_that_is_not_its_meanings_model_and_size(
    test_db: ScratchDb, size: int, label: str | None
) -> None:
    run(add_workspaces(test_db.app_url, TENANT))

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.company_pieces (tenant_id, section, source, blob_sha, position,"
                " title, body, read_at, meaning, meaning_by)"
                " VALUES ($1, 'company', 'a.md', $2, 0, 't', 'b', now(), $3::public.vector, $4)",
                TENANT, SHA_A, vector(size), label,
            )  # fmt: skip
        finally:
            await conn.close()

    with pytest.raises(asyncpg.CheckViolationError):
        run(body())


@pytest.mark.parametrize("size", [1, 256, 512, 768, 2000])
def test_any_size_from_1_to_2000_is_kept_with_its_own_label(test_db: ScratchDb, size: int) -> None:
    run(add_workspaces(test_db.app_url, TENANT))

    async def body() -> int:
        async with open_db(test_db.app_url) as db:
            rows = CompanyRows(db.scoped(TENANT))
            meanings = [[1.0] + [0.01] * (size - 1)]
            await rows.replace("a.md", SHA_A, [("t", "b")], at=NOW, meanings=meanings, meant_by=f"m@{size}")
            return (await rows.tally(f"m@{size}")).meant

    assert run(body()) == 1


# ---- the filter: two labels are never compared


def test_meaning_search_compares_only_the_active_label_and_words_still_find_the_rest(
    test_db: ScratchDb,
) -> None:
    run(add_workspaces(test_db.app_url, TENANT))

    async def body() -> dict[str, list[str]]:
        async with open_db(test_db.app_url) as db:
            rows = CompanyRows(db.scoped(TENANT))
            await rows.replace(
                "a.md",
                SHA_A,
                [("Alpha", "The first note.")],
                at=NOW,
                meanings=[[1.0, 0, 0, 0]],
                meant_by="m-a@4",
            )
            # The same size from another model, and the same model at another size: neither is compared.
            await rows.replace(
                "b.md",
                SHA_A,
                [("Beta", "The second note.")],
                at=NOW,
                meanings=[[1.0, 0, 0, 0]],
                meant_by="m-b@4",
            )
            await rows.replace(
                "c.md",
                SHA_A,
                [("Gamma", "The third note.")],
                at=NOW,
                meanings=[[1.0, 0, 0]],
                meant_by="m-a@3",
            )
            near = [1.0, 0.0, 0.0, 0.0]
            by_a4 = await rows.search("unrelated", limit=1, meaning=near, meant_by="m-a@4")
            by_a3 = await rows.search("unrelated", limit=1, meaning=[1.0, 0.0, 0.0], meant_by="m-a@3")
            # Words find a passage whatever its label (search uses words plus the rows that match).
            worded = await rows.search("second", limit=1, meaning=near, meant_by="m-a@4")
            return {
                "a4": [p.source for p in by_a4],
                "a3": [p.source for p in by_a3],
                "worded": [
                    p.source for p in await rows.search("second", limit=8, meaning=near, meant_by="x@4")
                ],
                "both": [p.source for p in worded],
            }

    found = run(body())
    assert found["a4"] == ["a.md"]
    assert found["a3"] == ["c.md"]
    assert found["worded"][0] == "b.md"  # no row has label x@4: words alone, no mixing, no error
    assert found["both"] == ["a.md"]  # meaning leads the blend at limit 1


# ---- the swap and the job


def test_a_documents_meanings_are_swapped_only_as_read_and_keep_when_it_was_read(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT))
    pieces = [("One", "The first part."), ("Two", "The second part.")]

    async def body() -> dict[str, Any]:
        async with open_db(test_db.app_url) as db:
            rows = KnowledgeRows(db.scoped(TENANT, PROJECT))
            await rows.replace(
                "README.md", SHA_A, pieces, at=NOW, meanings=[[1.0, 0], [0, 1.0]], meant_by="old@2"
            )
            kept = await rows.passages("README.md")
            assert kept is not None
            swapped = await rows.remean(kept, [[1.0, 0, 0], [0, 1.0, 0]], "new@3")
            after = await rows.tally("new@3")
            # The document changes (its own job read it again) before a second swap of the old read.
            await rows.replace("README.md", SHA_B, pieces[:1], at=NOW, meanings=None)
            late = await rows.remean(kept, [[1.0, 0, 0], [0, 1.0, 0]], "new@3")
            return {
                "kept": kept.pieces,
                "swapped": swapped,
                "after": (after.meant, after.total),
                "late": late,
                "now": await rows.passages("README.md"),
                "found": [
                    p.read_at for p in await rows.search("first", meaning=[1.0, 0, 0], meant_by="new@3")
                ],
            }

    found = run(body())
    assert found["kept"] == tuple(pieces)
    assert found["swapped"] is True
    assert found["after"] == (2, 2)
    assert found["late"] is False  # never over a newer read
    assert found["now"].blob_sha == SHA_B
    assert found["now"].pieces == tuple(pieces[:1])
    assert set(found["found"]) == {NOW}


class Model:
    """A pretend meaning model of 3 numbers."""

    def __init__(self) -> None:
        self.asked = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.asked += 1
        return [[1.0, float(len(t) % 7), 0.5] for t in texts]


def test_the_job_moves_every_passage_to_the_new_label_a_round_at_a_time(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT))
    new = MeaningModel("embed-b.0123abcd", 3)

    async def body() -> list[Any]:
        async with open_db(test_db.app_url) as db:
            board = CompanyRows(db.scoped(TENANT))
            project = KnowledgeRows(db.scoped(TENANT, PROJECT))
            for i in range(3):
                await board.replace(
                    f"docs/{i}.md", SHA_A, [("T", f"Body {i}."), ("U", f"More {i}.")], at=NOW,
                    meanings=[[1.0] + [0.0] * 767] * 2, meant_by=f"{GEMMA}@768",
                )  # fmt: skip
            await project.replace("README.md", SHA_A, [("T", "Readme.")], at=NOW, meanings=None)

            async def shelves() -> list[CompanyRows | KnowledgeRows]:
                return [board, project]

            job = Reembed(Meaning(Model(), new), shelves, per_round=4)
            await job.round()
            progress = job.progress()
            await job.round()
            tallies = [await board.tally(new.label), await project.tally(new.label)]
            return [progress, job.progress(), [(t.meant, t.total) for t in tallies]]

    progress, after, tallies = run(body())
    assert progress == (4, 7)  # two documents of two passages in the first round
    assert after is None
    assert tallies == [(6, 6), (1, 1)]


def test_a_swap_that_breaks_a_rule_is_refused_whole(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT))

    async def body() -> tuple[bool, int]:
        async with open_db(test_db.app_url) as db:
            rows = CompanyRows(db.scoped(TENANT))
            await rows.replace("a.md", SHA_A, [("T", "B.")], at=NOW, meanings=[[1.0, 0]], meant_by="old@2")
            kept = await rows.passages("a.md")
            assert kept is not None
            refused = False
            try:
                await rows.remean(kept, [[1.0, 0, 0]], "new@4")  # the label's size is not the meaning's
            except StoreError:
                refused = True
            return refused, (await rows.tally("old@2")).meant

    assert run(body()) == (True, 1)  # nothing half-done: the old passage and its meaning are still there
