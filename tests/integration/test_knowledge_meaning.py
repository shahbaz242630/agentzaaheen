"""Meaning search on a real database (ADR-037, F12 slice 3).

Each passage may be kept with its meaning (pgvector) and the model's name; a
question's meaning finds passages that share none of its words; only meanings
from the model asked count; the walls hold for meanings as for words; the jobs
add meanings to documents read before, and keep working (by words) while the
model is down. The migration refuses to run without pgvector.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway.meaning import Meaning, MeaningModel
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import (
    CompanyRows,
    Database,
    DatabaseSettings,
    KnowledgeRows,
    StoreError,
    migrate,
)
from agentzaaheen.core.store.migrations import MIGRATIONS
from tests import sample_install
from tests.integration.conftest import OWNER, Server, connect_as, drop_database, open_db, run
from tests.integration.test_dashboard_switches import _admin, _switches, laptop_url
from tests.integration.test_knowledge import SHA_A, PretendGitHub
from tools import knowledge_check, laptop_db
from tools.dashboard_github_keys import GitHubKeys
from tools.dashboard_knowledge import CompanySync, KnowledgeSync, LaptopCompanyKnowledge, LaptopKnowledge
from tools.dashboard_switches import LaptopSwitches

__all__ = ["laptop_url"]  # the pytest fixture shared with the switches tests

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
GEMMA = MeaningModel("embeddinggemma-300m", 768)  # the default meaning model, at its full size
DIMENSIONS = GEMMA.size
EMBEDDING_GEMMA = GEMMA.label  # every meaning is kept with its model and size (ADR-046 slice 5)
SHA_B = "b" * 40
BY_SLUG = {w.slug: w for w in sample_install.LAPTOP_WORKSPACES}
ZAAHEEN = BY_SLUG["zaaheen"]
# Topics a pretend model understands: any of these words in a text points its meaning that way.
TOPICS = (
    ("budget", "spend", "money", "usd"),
    ("server", "host", "vps", "machine"),
    ("passkey", "sign", "hello", "log"),
)


def meaning_of(text: str) -> list[float]:
    """The pretend model's meaning: one direction per topic named, plus a little of a last one."""
    lowered = text.lower()
    vector = [0.0] * DIMENSIONS
    for place, words in enumerate(TOPICS):
        vector[place] = float(sum(word in lowered for word in words))
    vector[-1] = 0.1
    return vector


class PretendModel:
    """Our server's meaning model, pretended: counts each request, and can be down."""

    def __init__(self, *, down: bool = False) -> None:
        self.down = down
        self.asked: list[list[str]] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.asked.append(list(texts))
        if self.down:
            raise SourceError(SourceErrorCode.UNAVAILABLE, "pretend: the model is down")
        return [meaning_of(t) for t in texts]


async def opened(url: SecretStr) -> Database:
    return await Database.open(DatabaseSettings(dsn=url))


def board(db: Database) -> CompanyRows:
    return CompanyRows(db.scoped(laptop_db.LAPTOP_TENANT))


def project(db: Database, slug: str) -> KnowledgeRows:
    return KnowledgeRows(db.scoped(laptop_db.LAPTOP_TENANT, BY_SLUG[slug].workspace_id))


def events(err: str) -> list[dict[str, Any]]:
    return [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]


PIECES = [
    ("Budget", "The first spend: one VPS at USD 20 to 50 a month."),
    ("Sign-in", "The dashboard asks for Windows Hello."),
]


# ---- the store


def test_a_question_finds_a_passage_by_meaning_with_none_of_its_words(laptop_url: SecretStr) -> None:
    async def body() -> list[Any]:
        db = await opened(laptop_url)
        try:
            rows = board(db)
            meanings = [meaning_of(f"{t} {b}") for t, b in PIECES]
            await rows.replace(
                "docs/budget.md", SHA_A, PIECES, at=NOW, meanings=meanings, meant_by="model-a@768"
            )
            question = "what money goes on a machine?"  # no word in common with either passage
            by_words = [p.title for p in await rows.search(question, limit=1)]
            far = "which machine costs were agreed?"  # its meaning is too far from both (0.68 from Budget)
            too_far = await rows.search(far, meaning=meaning_of(far), meant_by="model-a@768")
            by_meaning = [
                p.title
                for p in await rows.search(
                    question, limit=1, meaning=meaning_of(question), meant_by="model-a@768"
                )
            ]
            other_model = [
                p.title
                for p in await rows.search(
                    "sign", limit=2, meaning=meaning_of("vps budget"), meant_by="model-b@768"
                )
            ]
            return [
                by_words,
                [p.title for p in too_far],
                by_meaning,
                other_model,
                await rows.unmeant("model-a@768"),
                await rows.unmeant("model-b@768"),
            ]
        finally:
            await db.close()

    by_words, too_far, by_meaning, other_model, unmeant_a, unmeant_b = run(body())
    assert by_words == []  # no word matched, and nothing is added to make up the number
    assert too_far == []  # the nearest meaning, but still far away: not sent
    assert by_meaning == ["Budget"]
    assert other_model[0] == "Sign-in"  # another model's numbers are never compared: words only
    assert unmeant_a == set()
    assert unmeant_b == {"docs/budget.md"}


def test_meaning_leads_but_a_passage_both_find_rises(laptop_url: SecretStr) -> None:
    async def body() -> list[list[str]]:
        db = await opened(laptop_url)
        try:
            rows = project(db, "zaaheen")
            pieces = [
                ("Hosting", "Where the server lives."),
                ("Sign-in", "Windows Hello on the dashboard."),
                ("Money", "What we spend."),
            ]
            await rows.replace(
                "README.md",
                SHA_A,
                pieces,
                at=NOW,
                meanings=[meaning_of(f"{t} {b}") for t, b in pieces],
                meant_by="model-a@768",
            )
            asked = "hello passkey"  # words find Sign-in; meaning finds Sign-in too: it leads
            found = await rows.search(asked, meaning=meaning_of(asked), meant_by="model-a@768")
            mixed = "spend on the dashboard"  # meaning: Money; words: Sign-in (dashboard)
            both = await rows.search(mixed, meaning=meaning_of(mixed), meant_by="model-a@768")
            return [[p.title for p in found], [p.title for p in both]]
        finally:
            await db.close()

    found, both = run(body())
    assert found[0] == "Sign-in"
    assert both[:2] == ["Money", "Sign-in"]  # meaning first, then the word match


def test_passages_kept_without_meaning_are_found_by_words_and_listed_as_unmeant(
    laptop_url: SecretStr,
) -> None:
    async def body() -> list[Any]:
        db = await opened(laptop_url)
        try:
            rows = board(db)
            await rows.replace("docs/a.md", SHA_A, PIECES, at=NOW)
            found = [
                p.title for p in await rows.search("hello", meaning=meaning_of("hello"), meant_by="m@768")
            ]
            return [found, await rows.unmeant("m@768")]
        finally:
            await db.close()

    found, unmeant = run(body())
    assert found[0] == "Sign-in"
    assert unmeant == {"docs/a.md"}


def test_meanings_must_come_one_per_passage_with_their_model(laptop_url: SecretStr) -> None:
    async def body() -> list[str]:
        db = await opened(laptop_url)
        refused: list[str] = []
        try:
            rows = board(db)
            for meanings, by in [([meaning_of("x")], "m@768"), ([meaning_of("x")] * 2, None)]:
                try:
                    await rows.replace("docs/a.md", SHA_A, PIECES, at=NOW, meanings=meanings, meant_by=by)
                except ValueError:
                    refused.append("code")
            try:  # the database keeps a meaning only with a label of its own size
                await rows.replace(
                    "docs/a.md", SHA_A, PIECES[:1], at=NOW, meanings=[[1.0, 2.0]], meant_by="m@768"
                )
            except StoreError:
                refused.append("database")
            try:
                await rows.replace(
                    "docs/a.md", SHA_A, PIECES[:1], at=NOW, meanings=[[float("nan")] * 768], meant_by="m@768"
                )
            except ValueError:
                refused.append("not a number")
            return refused
        finally:
            await db.close()

    assert run(body()) == ["code", "code", "database", "not a number"]


def test_the_database_refuses_a_meaning_without_its_model_or_an_odd_model_name(laptop_url: SecretStr) -> None:
    vector = "[" + ",".join(["0.5"] * DIMENSIONS) + "]"

    async def body() -> int:
        refused = 0
        conn = await connect_as(laptop_url.get_secret_value(), laptop_db.LAPTOP_TENANT)
        try:
            for meaning, by in [(vector, None), (None, "model-a"), (vector, "Model A!")]:
                try:
                    await conn.execute(
                        "INSERT INTO agentzaaheen.company_pieces (tenant_id, section, source, blob_sha, "
                        "position, title, body, read_at, meaning, meaning_by) "
                        "VALUES ($1, 'company', 'a.md', $2, 0, 't', 'b', now(), $3::public.vector, $4)",
                        laptop_db.LAPTOP_TENANT,
                        SHA_A,
                        meaning,
                        by,
                    )
                except asyncpg.CheckViolationError:
                    refused += 1
        finally:
            await conn.close()
        return refused

    assert run(body()) == 3


def test_a_workspace_never_finds_another_workspaces_passage_by_meaning(laptop_url: SecretStr) -> None:
    async def body() -> list[str]:
        db = await opened(laptop_url)
        try:
            await project(db, "zaaheen").replace(
                "README.md",
                SHA_A,
                PIECES,
                at=NOW,
                meanings=[meaning_of(b) for _, b in PIECES],
                meant_by="m@768",
            )
            await project(db, "sandoq-kin").replace(
                "README.md", SHA_A, [("Sandoq Kin", "A family vault.")], at=NOW,
                meanings=[meaning_of("vault")], meant_by="m@768",
            )  # fmt: skip
            found = await project(db, "sandoq-kin").search(
                "family vps", meaning=meaning_of("vps budget vault"), meant_by="m@768"
            )
            return [p.body for p in found]
        finally:
            await db.close()

    assert run(body()) == ["A family vault."]  # its own only, never Zaaheen's budget


BEFORE_MEANING = tuple(m for m in MIGRATIONS if m.version < 27)  # 0027 needs pgvector


def test_the_migration_refuses_to_run_without_pgvector(server: Server) -> None:
    name = f"e_{uuid4().hex}"
    run(_admin(server, f"CREATE DATABASE {name} TEMPLATE template0 OWNER {OWNER}"))  # no extensions

    async def body() -> list[Any]:
        async with open_db(server.url(OWNER, server.owner_password, name)) as db:
            before = await migrate(db, BEFORE_MEANING)  # everything up to 0026 runs as before
            try:
                await migrate(db)
            except StoreError:
                refused = True
            else:
                refused = False
            async with db.connection() as conn:
                latest = await conn.fetchval("SELECT max(version) FROM agentzaaheen.schema_migrations")
        return [len(before), refused, latest]

    try:
        ran, refused, latest = run(body())
    finally:
        drop_database(server, name)
    assert ran == len(BEFORE_MEANING)
    assert refused
    assert latest == BEFORE_MEANING[-1].version  # nothing of 0027 (or later) was applied


# ---- the jobs and the searches


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def test_the_board_job_adds_meanings_to_documents_read_before_and_the_search_uses_them(
    laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        {
            "docs/05-DECISIONS.md": "# Decisions\n\nThe first spend: one VPS at USD 20 to 50 a month.",
            "docs/01-BRD.md": "# BRD\n\nThe dashboard asks for Windows Hello.",
        },
    )
    listed = ["docs/"]
    model = PretendModel()

    async def body() -> list[Any]:
        switches = _switches(laptop_url)
        try:
            await CompanySync(listed, switches.company_knowledge, clock=lambda: NOW, root=tmp_path).sync()
            before = await (await switches.company_knowledge()).unmeant(EMBEDDING_GEMMA)
            job = CompanySync(
                listed,
                switches.company_knowledge,
                clock=lambda: NOW,
                root=tmp_path,
                meaning=Meaning(model, GEMMA),
            )
            await job.sync()  # unchanged files, but read again for their meanings
            after = await (await switches.company_knowledge()).unmeant(EMBEDDING_GEMMA)
            asked = len(model.asked)
            await job.sync()  # nothing to do now
            search = LaptopCompanyKnowledge(switches.company_knowledge, meaning=Meaning(model, GEMMA))
            found = [p.source for p in await search.search("which machine costs were agreed?")]
            return [before, after, asked, len(model.asked), found]
        finally:
            await switches.close()

    before, after, asked, asked_later, found = run(body())
    assert before == {"docs/01-BRD.md", "docs/05-DECISIONS.md"}
    assert after == set()
    assert asked == 2  # one request per document
    assert asked_later == 3  # no passage asked again: only the question
    assert found[0] == "docs/05-DECISIONS.md"
    synced = [
        (e["changes"], e["meant"])
        for e in events(capsys.readouterr().err)
        if e["event"] == "company_docs_synced"
    ]
    assert synced == [(2, 0), (2, 2), (0, 0)]


def test_while_the_model_is_down_documents_are_kept_by_words_and_meanings_follow_later(
    laptop_url: SecretStr, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, {f"docs/{n}.md": f"# Doc {n}\n\nAbout the server {n}." for n in "abc"})
    model = PretendModel(down=True)

    async def body() -> list[Any]:
        switches = _switches(laptop_url)
        try:
            job = CompanySync(
                ["docs/"],
                switches.company_knowledge,
                clock=lambda: NOW,
                root=tmp_path,
                meaning=Meaning(model, GEMMA),
            )
            await job.sync()
            kept = sorted(await (await switches.company_knowledge()).known())
            asked_down = len(model.asked)
            await job.sync()  # still down: unchanged files are not written again
            asked_still = len(model.asked)
            search = LaptopCompanyKnowledge(switches.company_knowledge, meaning=Meaning(model, GEMMA))
            found = [p.source for p in await search.search("doc b server")]
            model.down = False
            await job.sync()
            return [
                kept,
                asked_down,
                asked_still,
                found,
                await (await switches.company_knowledge()).unmeant(EMBEDDING_GEMMA),
            ]
        finally:
            await switches.close()

    kept, asked_down, asked_still, found, unmeant = run(body())
    assert kept == ["docs/a.md", "docs/b.md", "docs/c.md"]
    assert asked_down == 1  # after the first failure, no more asking this round
    assert asked_still == 2
    assert found[0] == "docs/b.md"  # by words, the question's meaning being unavailable too
    assert unmeant == set()
    said = events(capsys.readouterr().err)
    synced = [(e["changes"], e["meant"]) for e in said if e["event"] == "company_docs_synced"]
    assert synced == [(3, 0), (0, 0), (3, 3)]
    assert [e["kind"] for e in said if e["event"] == "meaning_unavailable"] == [
        "passages",
        "passages",
        "question",
    ]


def test_the_project_job_adds_meanings_and_the_project_search_uses_them(laptop_url: SecretStr) -> None:
    github = PretendGitHub()
    model = PretendModel()

    async def body() -> list[Any]:
        switches = _switches(laptop_url)
        try:
            job = KnowledgeSync(
                {"zaaheen": ("README.md",)},
                lambda: sample_install.LAPTOP_WORKSPACES,
                switches.repos_in_use,
                switches.knowledge,
                keys=GitHubKeys(SecretStr("t" * 40)),
                clock=lambda: NOW,
                transport=httpx.MockTransport(github),
                meaning=Meaning(model, GEMMA),
            )
            await job.sync()
            first = list(github.reads)
            await job.sync()
            rows = await switches.knowledge(ZAAHEEN)
            search = LaptopKnowledge(switches.knowledge, meaning=Meaning(model, GEMMA))
            found = await search.search(ZAAHEEN, "where do my notes live?")
            return [first, github.reads[len(first) :], await rows.unmeant(EMBEDDING_GEMMA), found]
        finally:
            await switches.close()

    first, second, unmeant, found = run(body())
    assert first == ["shahbaz242630/zaaheen:README.md"]
    assert second == []
    assert unmeant == set()
    assert [p.source for p in found] == ["README.md"]
    assert len(model.asked) == 2  # the passages once, then the question


# ---- the scored test set, for the Board and by meaning


def test_the_test_set_scores_the_boards_questions_by_words_and_by_meaning(
    laptop_url: SecretStr, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    model = PretendModel()

    async def body() -> None:
        db = await opened(laptop_url)
        try:
            meanings = [meaning_of(f"{t} {b}") for t, b in PIECES]
            await board(db).replace(
                "docs/05-DECISIONS.md", SHA_A, PIECES, at=NOW, meanings=meanings, meant_by=EMBEDDING_GEMMA
            )
            for name in "abc":  # other documents, which match nothing asked
                await board(db).replace(f"docs/00-{name}.md", SHA_A, [("Other", "Nothing much.")], at=NOW)
        finally:
            await db.close()

    run(body())

    async def prepare() -> SecretStr:
        return laptop_url

    @asynccontextmanager
    async def pretend(url: SecretStr) -> AsyncIterator[Meaning | None]:
        yield Meaning(model, GEMMA)

    monkeypatch.setattr(laptop_db, "prepare", prepare)
    questions = tmp_path / "board.yaml"
    questions.write_text("- {q: 'what money goes on a machine?', expect: 'USD 20'}\n", encoding="utf-8")
    argv = [
        "--board",
        "--questions",
        str(questions),
        "--knowledge",
        str(tmp_path / "none.yaml"),
        "--min",
        "1",
    ]
    (tmp_path / "none.yaml").write_text("zaaheen: [README.md]\n", encoding="utf-8")
    assert knowledge_check.main(argv, meaning_for=pretend) == 1  # words alone: no match, nothing shown
    by_words = capsys.readouterr().out
    assert knowledge_check.main([*argv, "--meaning"], meaning_for=pretend) == 0
    by_meaning = capsys.readouterr().out
    assert "MISS [board] what money goes on a machine?" in by_words
    assert "score 0/1 by words (pass mark 1)" in by_words
    assert "PASS [board] what money goes on a machine?" in by_meaning
    assert "score 1/1 by words and meaning (pass mark 1)" in by_meaning
    assert len(model.asked) == 1


def test_a_board_question_needs_only_its_question_and_what_to_expect(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    questions = tmp_path / "board.yaml"
    questions.write_text("- {q: 'x?'}\n", encoding="utf-8")
    assert knowledge_check.main(["--board", "--questions", str(questions), "--min", "1"]) == 1
    assert capsys.readouterr().out.startswith("knowledge_check: ")


def _project_job(
    switches: LaptopSwitches, github: PretendGitHub, model: PretendModel | None
) -> KnowledgeSync:
    """The project job over ``switches`` (the test closes them, so no database connection is left open)."""
    return KnowledgeSync(
        {"zaaheen": ("README.md", "site/pages/")},
        lambda: sample_install.LAPTOP_WORKSPACES,
        switches.repos_in_use,
        switches.knowledge,
        keys=GitHubKeys(SecretStr("t" * 40)),
        clock=lambda: NOW,
        transport=httpx.MockTransport(github),
        meaning=Meaning(model, GEMMA) if model is not None else None,
    )


def test_the_project_job_reads_documents_again_for_their_meanings_and_not_while_the_model_is_down(
    laptop_url: SecretStr, capsys: pytest.CaptureFixture[str]
) -> None:
    github = PretendGitHub()
    model = PretendModel(down=True)

    async def body() -> list[Any]:
        switches = _switches(laptop_url)
        try:
            await _project_job(switches, github, None).sync()  # read before meaning search
            reads = [len(github.reads)]
            job = _project_job(switches, github, model)
            await job.sync()  # the model is down: one try, nothing written again
            reads.append(len(github.reads))
            model.down = False
            await job.sync()  # now every document is read again for its meanings
            reads.append(len(github.reads))
            await job.sync()
            reads.append(len(github.reads))
            unmeant = await (await switches.knowledge(ZAAHEEN)).unmeant(EMBEDDING_GEMMA)
            return [reads, unmeant]
        finally:
            await switches.close()

    reads, unmeant = run(body())
    assert reads == [2, 3, 5, 5]
    assert unmeant == set()
    synced = [
        (e["changes"], e["meant"])
        for e in events(capsys.readouterr().err)
        if e["event"] == "knowledge_synced"
    ]
    assert synced[0] == (2, 0)  # read before meaning search
    assert synced[1] == (0, 0)  # the model down: nothing written again
    assert synced[2][0] == 2  # both written again, with their meanings
    assert synced[2][1] >= 2
    assert synced[3] == (0, 0)


def test_a_project_question_finds_the_passage_that_means_it_among_several(laptop_url: SecretStr) -> None:
    model = PretendModel()

    async def body() -> list[str]:
        switches = _switches(laptop_url)
        try:
            rows = await switches.knowledge(ZAAHEEN)
            for name, (title, text) in {
                "a.md": ("Apps", "Works with your AI apps."),
                "b.md": ("Plans", "Pricing starts at USD 5."),
                "c.md": ("Mac", "Runs on Mac and Windows."),
                "d.md": ("Team", "Made in Dubai."),
            }.items():
                await rows.replace(
                    name,
                    SHA_A,
                    [(title, text)],
                    at=NOW,
                    meanings=[meaning_of(text)],
                    meant_by=EMBEDDING_GEMMA,
                )
            search = LaptopKnowledge(switches.knowledge, meaning=Meaning(model, GEMMA))
            return [p.source for p in await search.search(ZAAHEEN, "how much money is it?")]
        finally:
            await switches.close()

    assert run(body())[0] == "b.md"  # no word in common; words alone would show a.md, b.md, c.md by path
