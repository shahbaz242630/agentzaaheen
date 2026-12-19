"""The knowledge test set on a server (``tools.knowledge_check --server``): what it reads, with fakes only.

No database and no network: the bundle's secret and config folder are files in a temporary folder, the
model routes and the database handle are pretend, and the scoring itself is covered against a real
database in ``tests/integration/test_knowledge.py``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, urlsplit
from uuid import UUID

import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.knowledge import MAX_DOCUMENT_CHARS, PRODUCT_DOCUMENTS
from agentzaaheen.core.llm_gateway.meaning import Meaning
from agentzaaheen.core.policy.model_routes import EMBED_JOB, NO_ROUTES, ModelHost, ModelRoutes
from agentzaaheen.core.store import Database, Passage
from tools import bundle_start, knowledge_check, laptop_db
from tools.dashboard_models import NO_OWN, OwnAddresses
from tools.knowledge_check import Bundle, Question

SECRET = "pretend p@ss/word"  # a made-up secret with characters a URL must quote
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


def events(err: str) -> list[dict[str, Any]]:
    return [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]


def a_bundle(tmp_path: Path, *, secret: bool = True, env: dict[str, str] | None = None) -> Bundle:
    """A pretend app container: its data folder (with ``config/``) and its database secret file."""
    (tmp_path / "data" / "config").mkdir(parents=True)
    secret_file = tmp_path / "db_password"
    if secret:
        secret_file.write_text(f"{SECRET}\n", encoding="utf-8")
    return Bundle(data=tmp_path / "data", secret_file=secret_file, environ=env or {})


# ---- the database: the dashboard's own login, worked out, never set up


def test_the_bundle_logs_in_as_the_dashboard_with_the_password_set_up_derives(tmp_path: Path) -> None:
    bundle = a_bundle(tmp_path)
    parts = urlsplit(bundle.url().get_secret_value())
    # set_up derives the role's password from the admin URL's (quoted) password, so the login matches it.
    expected = laptop_db.derived_password(quote(SECRET, safe=""), laptop_db.APP)
    assert (parts.username, parts.password) == (laptop_db.APP, expected)
    assert (parts.hostname, parts.port, parts.path) == ("db", 5432, f"/{laptop_db.DATABASE}")
    assert bundle.here()


def test_the_database_host_is_the_one_the_bundle_names(tmp_path: Path) -> None:
    bundle = a_bundle(tmp_path, env={bundle_start.DB_HOST: "other-db"})
    assert urlsplit(bundle.url().get_secret_value()).hostname == "other-db"


def test_without_the_secret_it_is_not_the_bundle_and_has_no_login(tmp_path: Path) -> None:
    bundle = a_bundle(tmp_path, secret=False)
    assert not bundle.here()
    with pytest.raises(bundle_start.NotReadyError):
        bundle.url()


def test_the_bundle_reads_from_its_data_volume() -> None:
    bundle = Bundle()
    assert bundle.config == Path("/data/config")
    assert bundle.vault_key == Path("/data/keys/vault.key")
    assert bundle.secret_file == Path("/run/secrets/db_password")


def test_on_the_server_without_the_secret_it_says_why_and_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = a_bundle(tmp_path, secret=False)
    (bundle.config / "knowledge-questions.yaml").write_text(
        "- {project: zaaheen, q: 'what is it for?', expect: memory}\n", encoding="utf-8"
    )
    assert knowledge_check.main(["--server", "--min", "1"], bundle=bundle) == 1
    out, err = capsys.readouterr()
    assert "the bundle's database secret is not here" in out
    said = [e for e in events(err) if e["event"] == "knowledge_check_not_run"]
    assert len(said) == 1
    assert "what is it for" not in err  # never a question in the log


# ---- the model hosts: the bundle's own start-up list, read by its own reader


def test_no_model_hosts_file_gives_no_start_up_host(tmp_path: Path) -> None:
    assert knowledge_check.bundle_hosts(tmp_path) == (None, NO_OWN)


def test_the_model_hosts_file_gives_the_dashboards_start_up_hosts(tmp_path: Path) -> None:
    (tmp_path / "model-hosts.yaml").write_text(
        "chat: http://host.docker.internal:8766\nembed: http://host.docker.internal:8767\nkey: true\n",
        encoding="utf-8",
    )
    assert knowledge_check.bundle_hosts(tmp_path) == (
        "http://host.docker.internal:8766",
        OwnAddresses("http://host.docker.internal:8767", None, local_key=True),
    )


# ---- the meaning model: the tenant's meaning host, its slots opened from the vault


class PretendDb:
    """The database handle the vault slots are made on: nothing is ever read from it here."""

    def __init__(self) -> None:
        self.closed = False

    def scoped(self, *_: object) -> object:
        return object()

    async def close(self) -> None:
        self.closed = True


def meaning_host(base_url: str = "http://127.0.0.1:8767", *, tested: bool = True) -> ModelHost:
    return ModelHost(
        label="local-meaning",
        kind="openai_compatible",
        base_url=base_url,
        upstream_model="embeddinggemma",
        trust="private",
        uses=frozenset({"embed"}),
        embed_dims=768 if tested else None,
        host_id=UUID(int=7),
    )


def meaning_with(  # the bundle's meaning, with pretend routes and database; what each was given
    tmp_path: Path, routes: ModelRoutes, db: PretendDb
) -> tuple[Meaning | None, list[Any]]:
    bundle = a_bundle(tmp_path)
    (bundle.config / "model-hosts.yaml").write_text(
        "chat: http://127.0.0.1:8766\nembed: http://127.0.0.1:8767\n", encoding="utf-8"
    )
    asked: list[Any] = []

    async def routes_of(url: SecretStr, tenant: UUID, model_url: str | None, **kw: Any) -> ModelRoutes:
        asked.append((url, tenant, model_url, kw["own"]))
        return routes

    async def open_db(url: SecretStr) -> Database:
        return cast("Database", db)

    async def body() -> Meaning | None:
        async with knowledge_check.bundle_meaning(
            SecretStr("postgresql://x"), bundle=bundle, routes_of=routes_of, open_db=open_db
        ) as meaning:
            return meaning

    return asyncio.run(body()), asked


def test_the_meaning_host_is_reached_as_the_dashboard_reaches_it(tmp_path: Path) -> None:
    db = PretendDb()
    meaning, asked = meaning_with(tmp_path, ModelRoutes({EMBED_JOB: meaning_host()}, "rows"), db)
    assert isinstance(meaning, Meaning)
    assert asked == [
        (
            SecretStr("postgresql://x"),
            laptop_db.LAPTOP_TENANT,
            "http://127.0.0.1:8766",
            OwnAddresses("http://127.0.0.1:8767", None),
        )
    ]
    assert db.closed  # the vault's handle is closed once the check is done


@pytest.mark.parametrize(
    "routes",
    [NO_ROUTES, ModelRoutes({EMBED_JOB: meaning_host(tested=False)}, "rows")],
    ids=["no meaning host", "never tested"],
)
def test_without_a_tested_meaning_host_it_searches_by_words_and_says_so(
    tmp_path: Path, routes: ModelRoutes, capsys: pytest.CaptureFixture[str]
) -> None:
    db = PretendDb()
    assert meaning_with(tmp_path, routes, db)[0] is None
    assert "searched by words only" in capsys.readouterr().out
    assert not db.closed  # never opened


def test_a_refused_meaning_address_searches_by_words(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = PretendDb()
    routes = ModelRoutes({EMBED_JOB: meaning_host("http://10.0.0.5:8767")}, "rows")
    assert meaning_with(tmp_path, routes, db)[0] is None
    assert "address is refused" in capsys.readouterr().out
    assert db.closed


# ---- the run: the bundle's lists, its database and its meaning model


@pytest.fixture
def scored(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Scoring pretended: what each run was given; every question that is not a known gap passes."""
    given: list[Any] = []

    async def score(
        url: SecretStr,
        questions: Sequence[Question],
        listed: dict[str, tuple[str, ...]],
        meaning: Meaning | None = None,
    ) -> int:
        given.append((url, [q.question for q in questions], listed, meaning))
        return sum(not q.known_gap for q in questions)

    @asynccontextmanager
    async def bundle_meaning(url: SecretStr, *, bundle: Bundle) -> AsyncIterator[Meaning | None]:
        yield cast("Meaning", "pretend meaning")

    monkeypatch.setattr(knowledge_check, "score", score)
    monkeypatch.setattr(knowledge_check, "bundle_meaning", bundle_meaning)
    return given


def test_on_the_server_the_board_is_scored_from_the_config_folder_by_meaning(
    tmp_path: Path, scored: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = a_bundle(tmp_path)
    (bundle.config / "company-questions.yaml").write_text(
        "- {q: 'which server do we run?', expect: VPS}\n- {q: 'prices?', expect: AED, known_gap: true}\n",
        encoding="utf-8",
    )
    argv = ["--server", "--board", "--meaning", "--min", "1"]
    assert knowledge_check.main(argv, bundle=bundle) == 0
    out, err = capsys.readouterr()
    [(url, questions, listed, meaning)] = scored
    assert url == bundle.url()
    assert questions == ["which server do we run?", "prices?"]
    assert listed == {}  # no knowledge.yaml in the config folder: no project lists
    assert meaning == "pretend meaning"
    assert "score 1/1 by words and meaning (pass mark 1)" in out
    [line] = [e for e in events(err) if e["event"] == "knowledge_check_scored"]
    assert [line[k] for k in ("count", "checked", "how", "source")] == [1, 1, "words and meaning", "server"]
    assert "which server" not in err  # never a question in the log


def test_inside_the_container_the_server_is_found_without_being_named(
    tmp_path: Path, scored: list[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = a_bundle(tmp_path)
    (bundle.config / "knowledge-questions.yaml").write_text(
        "- {project: zaaheen, q: 'what is it for?', expect: memory}\n", encoding="utf-8"
    )
    (bundle.config / "knowledge.yaml").write_text("zaaheen: [README.md]\n", encoding="utf-8")
    assert knowledge_check.main(["--min", "2"], bundle=bundle) == 1  # 1 passed, below the mark
    [(_, questions, listed, meaning)] = scored
    assert (questions, listed, meaning) == (["what is it for?"], {"zaaheen": ("README.md",)}, None)
    out, err = capsys.readouterr()
    assert "score 1/1 by words (pass mark 2)" in out
    assert [e["source"] for e in events(err) if e["event"] == "knowledge_check_scored"] == ["server"]


def test_on_the_server_given_lists_win(tmp_path: Path, scored: list[Any]) -> None:
    bundle = a_bundle(tmp_path)
    questions = tmp_path / "mine.yaml"
    questions.write_text("- {project: zaaheen, q: 'x?', expect: y}\n", encoding="utf-8")
    listed = tmp_path / "listed.yaml"
    listed.write_text("zaaheen: [docs/]\n", encoding="utf-8")
    argv = ["--server", "--questions", str(questions), "--knowledge", str(listed), "--min", "1"]
    assert knowledge_check.main(argv, bundle=bundle) == 0
    assert scored[0][1:3] == (["x?"], {"zaaheen": ("docs/",)})


def test_on_the_server_missing_questions_are_said(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bundle = a_bundle(tmp_path)
    assert knowledge_check.main(["--server", "--min", "1"], bundle=bundle) == 1
    assert capsys.readouterr().out.startswith("knowledge_check: ")


# ---- what the chat is shown: whole passages, within the documents' size cap


def passage(n: int, size: int) -> Passage:
    return Passage(source=f"docs/{n}.md", position=0, title=f"Part {n}", body="x" * size, read_at=NOW)


def test_only_the_passages_that_fit_the_chats_cap_are_shown() -> None:
    small, big = passage(1, 300), passage(2, MAX_DOCUMENT_CHARS)
    assert knowledge_check.shown([small, big, passage(3, 10)], PRODUCT_DOCUMENTS) == [small]
    assert knowledge_check.shown([], PRODUCT_DOCUMENTS) == []


def test_a_question_passes_only_on_what_is_shown() -> None:
    question = Question(project="zaaheen", question="q", expect=("needle",))
    kept = Passage(source="a.md", position=0, title="A", body="hay", read_at=NOW)
    long = "needle " + "x" * MAX_DOCUMENT_CHARS
    cut = Passage(source="b.md", position=0, title="B", body=long, read_at=NOW)
    assert not knowledge_check.passes(question, knowledge_check.shown([kept, cut], PRODUCT_DOCUMENTS))
    assert knowledge_check.passes(question, [kept, cut])


def test_a_long_title_is_shown_with_its_start_and_its_own_heading() -> None:
    title = "OBSERVABILITY: see it break, find where, know what good looks like > 3. R1: detection in 60 s"
    line = knowledge_check.shown_title(title)
    assert len(line) == 70
    assert line.startswith("OBSERVABILITY")
    assert line.endswith("3. R1: detection in 60 s")  # the passage's own heading, never cut to "> 3"
    assert knowledge_check.shown_title("Short > Part") == "Short > Part"
