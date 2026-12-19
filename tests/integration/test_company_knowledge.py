"""Our own documents for the Board's chat only, on a real database (ADR-037, F12 slice 2).

The ``company`` passages are kept and searched like a project's, at tenant
level; the database shows them only to work with no workspace set, so no
project's chat, agent or job can find them, even with hand-written SQL. The
update job reads files from a folder on this laptop: only listed documents,
only when they changed, never one holding a secret, never one outside the
folder.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.sdk import docs as sdk_docs
from agentzaaheen.core.store import CompanyRows, Database, DatabaseSettings, StoreError, StoreErrorCode
from agentzaaheen.core.store import knowledge as store_knowledge
from tests import sample_install
from tests.integration.conftest import connect_as, run
from tests.integration.test_dashboard_switches import _switches, laptop_url
from tools import laptop_db
from tools.dashboard_knowledge import (
    MAX_COMPANY_BYTES,
    CompanySync,
    LaptopCompanyKnowledge,
    _usable,
    blob_id,
    company_files,
)

__all__ = ["laptop_url"]  # the pytest fixture shared with the switches tests

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
SHA_A, SHA_B = "a" * 40, "b" * 40
ZAAHEEN = next(w for w in sample_install.LAPTOP_WORKSPACES if w.slug == "zaaheen")
TOKEN = "gh" + "p_" + "x1" * 18  # looks like a GitHub key (built here so no scanner mistakes this file)


async def opened(url: SecretStr) -> Database:
    return await Database.open(DatabaseSettings(dsn=url))


def board(db: Database) -> CompanyRows:
    return CompanyRows(db.scoped(laptop_db.LAPTOP_TENANT))


def events(err: str) -> list[dict[str, Any]]:
    return [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]


# ---- the store


def test_the_boards_passages_are_kept_searched_replaced_whole_and_dropped(laptop_url: SecretStr) -> None:
    async def body() -> list[Any]:
        db = await opened(laptop_url)
        try:
            rows = board(db)
            await rows.replace(
                "docs/05-DECISIONS.md",
                SHA_A,
                [
                    (
                        "Decisions > ADR-037",
                        "Knowledge bank: retrieval before training, sections with readers.",
                    ),
                    ("Decisions > ADR-039", "A workspace per project, walled off by the database."),
                ],
                at=NOW,
            )
            await rows.replace("docs/01-BRD.md", SHA_A, [("BRD", "What the business needs.")], at=NOW)
            found = [p.title for p in await rows.search("which ADR covers the knowledge bank?")]
            await rows.replace("docs/05-DECISIONS.md", SHA_B, [("Decisions", "Rewritten.")], at=NOW)
            after = [p.body for p in await rows.search("rewritten business walled")]
            gone = await rows.drop(["docs/01-BRD.md", "never-kept.md"])
            return [found, after, gone, await rows.known()]
        finally:
            await db.close()

    found, after, gone, known = run(body())
    assert found[0] == "Decisions > ADR-037"
    assert "Decisions > ADR-039" not in found[:1]
    assert sorted(after) == [
        "Rewritten.",
        "What the business needs.",
    ]  # the old passages went with the change
    assert gone == 1
    assert known == {"docs/05-DECISIONS.md": SHA_B}


def test_a_workspace_handle_is_refused_by_the_code() -> None:
    class Scope:
        tenant_id = laptop_db.LAPTOP_TENANT
        workspace_id = ZAAHEEN.workspace_id

    with pytest.raises(StoreError) as caught:
        CompanyRows(Scope())  # type: ignore[arg-type]  # only its two attributes are read
    assert caught.value.code is StoreErrorCode.DENIED


def test_no_workspace_can_see_the_boards_passages_even_with_hand_written_sql(laptop_url: SecretStr) -> None:
    async def body() -> list[int]:
        db = await opened(laptop_url)
        try:
            await board(db).replace("docs/03-SECURITY.md", SHA_A, [("Security", "Our rules.")], at=NOW)
        finally:
            await db.close()
        url = laptop_url.get_secret_value()
        seen: list[int] = []
        for tenant, workspace in [
            (laptop_db.LAPTOP_TENANT, None),  # the Board: sees it
            (laptop_db.LAPTOP_TENANT, ZAAHEEN.workspace_id),  # a project's chat or agent: never
            (uuid4(), None),  # another tenant's Board: never
        ]:
            conn = await connect_as(url, tenant, workspace)
            try:
                seen.append(await conn.fetchval("SELECT count(*) FROM agentzaaheen.company_pieces"))
            finally:
                await conn.close()
        return seen

    assert run(body()) == [1, 0, 0]


def test_a_workspace_cannot_write_into_the_boards_documents(laptop_url: SecretStr) -> None:
    async def body() -> None:
        url = laptop_url.get_secret_value()
        conn = await connect_as(url, laptop_db.LAPTOP_TENANT, ZAAHEEN.workspace_id)
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.company_pieces"
                " (tenant_id, section, source, blob_sha, position, title, body, read_at)"
                " VALUES ($1, 'company', 'a.md', $2, 0, 'T', 'B', $3)",
                laptop_db.LAPTOP_TENANT,
                SHA_A,
                NOW,
            )
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(body())


def test_the_database_refuses_odd_rows(laptop_url: SecretStr) -> None:
    async def body() -> int:
        db = await opened(laptop_url)
        refused = 0
        try:
            rows = board(db)
            for source, sha, piece in [
                ("../outside.md", SHA_A, ("T", "B")),
                ("a.md", "not-a-sha", ("T", "B")),
                ("a.md", SHA_A, ("T", "x" * 4001)),
                ("a.md", SHA_A, ("", "B")),
            ]:
                try:
                    await rows.replace(source, sha, [piece], at=NOW)
                except StoreError:
                    refused += 1
        finally:
            await db.close()
        conn = await connect_as(laptop_url.get_secret_value(), laptop_db.LAPTOP_TENANT)
        try:  # only the company section lives here
            await conn.execute(
                "INSERT INTO agentzaaheen.company_pieces"
                " (tenant_id, section, source, blob_sha, position, title, body, read_at)"
                " VALUES ($1, 'products', 'a.md', $2, 0, 'T', 'B', $3)",
                laptop_db.LAPTOP_TENANT,
                SHA_A,
                NOW,
            )
        except asyncpg.CheckViolationError:
            refused += 1
        finally:
            await conn.close()
        return refused

    assert run(body()) == 5


@pytest.mark.parametrize("name", [f.name for f in dataclasses.fields(store_knowledge._Queries)])
def test_each_board_query_is_its_workspace_twin_apart_from_the_table_and_key(name: str) -> None:
    ours = getattr(store_knowledge._BOARD, name)
    theirs = getattr(store_knowledge._WORKSPACE, name)
    twin = (
        theirs.replace("agentzaaheen.knowledge_pieces", "agentzaaheen.company_pieces")
        .replace("project_id = $2", "$2::uuid IS NULL")
        .replace("(tenant_id, project_id, section,", "(tenant_id, section,")
        .replace("SELECT $1, $2, $3,", "SELECT $1, $3,")
    )
    if name == "add":
        twin += "WHERE $2::uuid IS NULL\n"
    assert ours == twin


# ---- the files on this laptop


def _write(root: Path, files: dict[str, str | bytes]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")


def test_only_listed_documents_inside_the_folder_are_used(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "docs/01-BRD.md": "# BRD\nWhat we need.",
            "docs/notes.json": "{}",
            "docs/handoffs/phases/P5.md": "# P5\nThe agents.",
            "docs/handoffs/phases/_TEMPLATE.md": "# Template",
            "docs/handoffs/phases/deep/F12.md": "# F12\nKnowledge.",
            "docs/handoffs/phases/big.md": "x" * (MAX_COMPANY_BYTES + 1),
            "docs/empty/readme.json": "{}",
        },
    )
    (tmp_path / "docs" / "nothing").mkdir()
    found, unused = company_files(
        tmp_path,
        [
            "docs/01-BRD.md",
            "docs/notes.json",
            "docs/missing.md",
            "docs/handoffs/phases/",
            "docs/empty/",
            "docs/nothing/",
        ],
    )
    assert sorted(found) == [
        "docs/01-BRD.md",
        "docs/handoffs/phases/P5.md",
        "docs/handoffs/phases/deep/F12.md",
    ]
    # notes.json (not a document), missing.md, big.md, the folder's non-document file, the empty folder
    assert unused == 5


def test_a_link_out_of_the_folder_is_never_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("# Private\nNot ours to read.", encoding="utf-8")
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    try:
        os.symlink(outside, root / "docs" / "link.md")
    except OSError:
        pytest.skip("this machine cannot make links without extra rights")
    found, unused = company_files(root, ["docs/link.md", "docs/"])
    assert found == {}
    assert unused == 2


def test_a_file_outside_the_folder_is_never_used_however_it_is_reached(tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("# Private\nNot ours to read.", encoding="utf-8")
    root = tmp_path / "repo"
    root.mkdir()
    assert _usable(root.resolve(), outside) is None  # as a link or a junction would resolve to


def test_there_is_a_limit_on_how_many_files_are_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, {f"docs/{n}.md": f"# {n}" for n in range(4)})
    monkeypatch.setattr("tools.dashboard_knowledge.MAX_COMPANY_FILES", 3)
    found, unused = company_files(tmp_path, ["docs/"])
    assert len(found) == 3
    assert unused == 1


def test_the_blob_id_is_the_one_git_gives() -> None:
    assert blob_id(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"  # git hash-object


# ---- the update job and the Board's search


def test_the_job_reads_changed_files_drops_unlisted_ones_and_never_keeps_a_secret(
    laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        {
            "docs/01-BRD.md": "# BRD\nWhat the business needs.",
            "docs/handoffs/MASTER-HANDOFF.md": "# Master\nWhere we are.",
            "docs/handoffs/phases/P5.md": f"# P5\nThe server key is {TOKEN}.",
        },
    )
    listed = ["docs/01-BRD.md", "docs/handoffs/MASTER-HANDOFF.md", "docs/handoffs/phases/"]

    async def body() -> list[Any]:
        switches = _switches(laptop_url)
        try:
            job = CompanySync(listed, switches.company_knowledge, clock=lambda: NOW, root=tmp_path)
            search = LaptopCompanyKnowledge(switches.company_knowledge)
            await job.sync()
            first = sorted(await (await switches.company_knowledge()).known())
            asked = [p.source for p in await search.search("what does the business need?")]
            await job.sync()  # nothing changed: nothing read again
            _write(tmp_path, {"docs/handoffs/MASTER-HANDOFF.md": f"# Master\nNow with {TOKEN}."})
            job2 = CompanySync(listed[1:], switches.company_knowledge, clock=lambda: NOW, root=tmp_path)
            await job2.sync()  # the BRD is no longer listed; the master now holds a secret
            last = sorted(await (await switches.company_knowledge()).known())
            return [first, asked, last]
        finally:
            await switches.close()

    first, asked, last = run(body())
    assert first == ["docs/01-BRD.md", "docs/handoffs/MASTER-HANDOFF.md"]  # P5 holds a key: never kept
    assert asked[0] == "docs/01-BRD.md"
    assert last == []  # the BRD was dropped, and the master's earlier copy went once it held a secret
    said = events(capsys.readouterr().err)
    synced = [
        (e["entries"], e["changes"], e["removed"]) for e in said if e.get("event") == "company_docs_synced"
    ]
    assert synced == [(2, 2, 0), (2, 0, 0), (0, 0, 2)]
    assert [e["entries"] for e in said if e.get("event") == "company_docs_secret"] == [1, 1, 2]
    assert all(TOKEN not in json.dumps(e) for e in said)


def test_a_new_way_of_cutting_documents_reads_every_document_again_by_itself(
    laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, {"docs/01-BRD.md": "# BRD\nWhat the business needs."})

    async def body() -> list[str]:
        switches = _switches(laptop_url)
        try:
            listed = ["docs/01-BRD.md"]
            job = CompanySync(listed, switches.company_knowledge, clock=lambda: NOW, root=tmp_path)
            await job.sync()
            await job.sync()  # the same file, cut the same way: not read again
            monkeypatch.setattr(sdk_docs, "CUT_VERSION", sdk_docs.CUT_VERSION + 1)
            await job.sync()  # the same file, cut a new way: read again, with no step by hand
            return list((await (await switches.company_knowledge()).known()).values())
        finally:
            await switches.close()

    (kept,) = run(body())
    assert kept == sdk_docs.kept_id(blob_id((tmp_path / "docs/01-BRD.md").read_bytes()))  # the new way's id
    said = events(capsys.readouterr().err)
    assert [e["changes"] for e in said if e.get("event") == "company_docs_synced"] == [1, 0, 1]


def test_unusable_files_are_said(
    laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async def body() -> None:
        switches = _switches(laptop_url)
        try:
            await CompanySync(
                ["docs/missing.md"], switches.company_knowledge, clock=lambda: NOW, root=tmp_path
            ).sync()
        finally:
            await switches.close()

    run(body())
    said = events(capsys.readouterr().err)
    assert [e["entries"] for e in said if e.get("event") == "company_docs_missing"] == [1]


def test_a_database_failure_or_our_own_bug_is_said_and_the_next_round_tries_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async def down() -> CompanyRows:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def bug() -> CompanyRows:
        raise RuntimeError("our own bug")

    run(CompanySync(["docs/"], down, clock=lambda: NOW, root=tmp_path).sync())
    run(CompanySync(["docs/"], bug, clock=lambda: NOW, root=tmp_path).sync())
    said = [e["event"] for e in events(capsys.readouterr().err)]
    assert "company_docs_failed" in said
    assert "company_docs_crashed" in said


def test_a_search_that_cannot_reach_the_database_gives_no_passages(
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def down() -> CompanyRows:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    assert run(LaptopCompanyKnowledge(down).search("anything")) == []
    assert '"company_docs_search_failed"' in capsys.readouterr().err


def test_the_job_starts_its_first_round_at_once_and_stops(laptop_url: SecretStr, tmp_path: Path) -> None:
    _write(tmp_path, {"docs/a.md": "# A\nAlpha."})

    async def body() -> list[str]:
        switches = _switches(laptop_url)
        try:
            job = CompanySync(["docs/"], switches.company_knowledge, clock=lambda: NOW, root=tmp_path)
            await job.start()
            for _ in range(100):
                known = await (await switches.company_knowledge()).known()
                if known:
                    break
                await asyncio.sleep(0.05)
            await job.close()
            return sorted(known)
        finally:
            await switches.close()

    assert run(body()) == ["docs/a.md"]
