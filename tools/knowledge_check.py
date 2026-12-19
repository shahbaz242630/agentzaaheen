"""The knowledge bank's scored test set (ADR-037, F12 slice 1): do real questions find the right passages?

Each test question names a project, the question as the Chairman would ask
it, and one or more phrases (``|`` between them) that should appear in the
passages the chat would be shown. The check searches the laptop database
exactly as the chat does (the best matches only; the project's overview for a
question with no telling words) and passes a question when any phrase is in those passages. It
prints each result and the score, and fails below ``--min``.

The questions live in a local file (``projects/knowledge-questions.yaml``,
git-ignored), because most product documents are in private repositories.
Run it after changing the documents, the list, the cutting or the search:

    uv run python -m tools.knowledge_check --min 10

A question marked ``known_gap`` is shown but not scored: an answer we know the
documents cannot give yet (prices filled in when the site is built).

``--board`` scores the Board's chat instead (F12 slice 3): our own documents,
with questions in ``projects/company-questions.yaml`` (no ``project``).
``--meaning`` searches as the chat does with meaning search on, asking our
server's meaning model for each question's meaning (the laptop database's saved
server token and model key, as the dashboard uses them):

    uv run python -m tools.knowledge_check --board --meaning --min 19

A question passes only on the passages the chat would really send with it:
none for a question the chat searches no documents for (a request to act, a
question about the dashboard's own state: ``no_documents_needed``), and the best
passages that fit in ``MAX_DOCUMENT_CHARS`` characters, whole passages only. A
passage found but cut is shown as ``cut``.

**On a server (``--server``)**, inside the bundle's app container (ADR-047),
it reads exactly what the live dashboard reads there, and writes nothing:

- the database: the bundle's ``db`` container, logged in as the dashboard
  (``tools.bundle_start``'s address and Compose secret,
  ``tools.laptop_db.app_url``); nothing is set up or changed;
- the meaning model: the tenant's meaning host (Customize, Models), or what
  ``config/model-hosts.yaml`` names while it has none, its token and key opened
  from the vault (``/data/keys/vault.key``) for each question, with the
  dashboard's own wait (``MEANING_TIMEOUT_S``);
- the lists: from the app data's ``config`` folder unless given:
  ``knowledge-questions.yaml`` (``company-questions.yaml`` with ``--board``)
  and ``knowledge.yaml``. Copy the question lists there first.

    sudo docker exec agentzaaheen-app-1 python -m tools.knowledge_check --server --board --meaning --min 19

``--server`` is also taken when the bundle's database secret is there
(``/run/secrets/db_password``). The results are printed for the operator; the
log line says only the score.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import yaml
from pydantic import SecretStr

from agentzaaheen.core.api.knowledge import (
    COMPANY_DOCUMENTS,
    MAX_DOCUMENT_CHARS,
    PRODUCT_DOCUMENTS,
    documents_text,
    fitted,
    no_documents_needed,
)
from agentzaaheen.core.auth import Site
from agentzaaheen.core.llm_gateway.meaning import Meaning
from agentzaaheen.core.net import NetError
from agentzaaheen.core.policy.model_routes import ModelRoutes, meaning_model
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    CompanyRows,
    Database,
    DatabaseSettings,
    KnowledgeRows,
    Passage,
    WorkspaceRow,
    WorkspaceRows,
)
from tools import bundle_start, config_folder, laptop_db, vault_key
from tools.dashboard import MEANING_TIMEOUT_S, load_plugins
from tools.dashboard_knowledge import LaptopCompanyKnowledge, LaptopKnowledge, knowledge_list
from tools.dashboard_models import NO_OWN, OUR_MODEL_HOST, OwnAddresses, model_client, model_routes
from tools.dashboard_switches import LaptopSwitches
from tools.model_check import VaultSlots

QUESTIONS = Path("projects/knowledge-questions.yaml")
BOARD_QUESTIONS = Path("projects/company-questions.yaml")
LISTED = Path("projects/knowledge.yaml")
# On a server, inside the bundle's app container: the same lists, in the app data's config folder.
SERVER_QUESTIONS = "knowledge-questions.yaml"
SERVER_BOARD_QUESTIONS = "company-questions.yaml"
SERVER_LISTED = "knowledge.yaml"
BOARD = "board"  # the project name a Board question is shown with
LAPTOP, SERVER = "laptop", "server"  # where the check ran, for its log line
MeaningFor = Callable[[SecretStr], AbstractAsyncContextManager[Meaning | None]]
RoutesOf = Callable[..., Awaitable[ModelRoutes]]
OpenDb = Callable[[SecretStr], Awaitable[Database]]


@dataclass(frozen=True)
class Question:
    """One test question and the phrases its passages should hold."""

    project: str
    question: str
    expect: tuple[str, ...]
    known_gap: bool = False


def load_questions(path: Path, *, board: bool = False) -> list[Question]:
    """The test questions in ``path`` (``board``: the Board's, with no project); a broken file raises."""
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, list) or not loaded:
        raise ValueError(f"{path} must be a list of questions")
    needed = ("q", "expect") if board else ("project", "q", "expect")
    questions: list[Question] = []
    for entry in loaded:
        if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) for k in needed):
            raise ValueError(f"{path}: each question needs {', '.join(needed)}")
        questions.append(
            Question(
                project=BOARD if board else entry["project"],
                question=entry["q"],
                expect=tuple(p.strip() for p in entry["expect"].split("|") if p.strip()),
                known_gap=entry.get("known_gap") is True,
            )
        )
    return questions


def shown(found: Sequence[Passage], kind: str) -> list[Passage]:
    """The passages the chat sends of ``found`` (best first): those whose text fits ``MAX_DOCUMENT_CHARS``."""
    return fitted(found, lambda some: documents_text(some, kind), MAX_DOCUMENT_CHARS)


def shown_title(title: str, limit: int = 70) -> str:
    """``title`` in at most ``limit`` characters for the operator: its start and its own heading (the end).

    A long document title used to fill the line, so a passage showed as "... > 3" with its heading cut.
    """
    if len(title) <= limit:
        return title
    head = (limit - 1) // 3
    return f"{title[:head].rstrip()}…{title[len(title) - (limit - 1 - head) :]}"


def passes(question: Question, found: Sequence[Passage]) -> bool:
    """Whether any expected phrase is in the passages found (case does not matter)."""
    text = " ".join(f"{p.title} {p.body}" for p in found).lower()
    return any(phrase.lower() in text for phrase in question.expect)


async def score(
    url: SecretStr,
    questions: Sequence[Question],
    listed: dict[str, tuple[str, ...]],
    meaning: Meaning | None = None,
) -> int:
    """Search every question as the chat would; print each result; the number that passed."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=2))

    async def rows(workspace: WorkspaceRow) -> KnowledgeRows:
        return KnowledgeRows(db.scoped(laptop_db.LAPTOP_TENANT, workspace.workspace_id))

    async def board() -> CompanyRows:
        return CompanyRows(db.scoped(laptop_db.LAPTOP_TENANT))

    search = LaptopKnowledge(rows, listed, meaning=meaning)
    ours = LaptopCompanyKnowledge(board, meaning=meaning)
    passed = 0
    try:
        # The install's own projects, as the dashboard has them (a fresh install has none).
        by_slug = {w.slug: w for w in await WorkspaceRows(db.scoped(laptop_db.LAPTOP_TENANT)).workspaces()}
        for question in questions:
            workspace = by_slug.get(question.project)
            skipped = no_documents_needed(question.question)  # the chat searches nothing for it
            kind = COMPANY_DOCUMENTS if question.project == BOARD else PRODUCT_DOCUMENTS
            if skipped is not None:
                found = []
            elif question.project == BOARD:
                found = await ours.search(question.question)
            else:
                found = [] if workspace is None else await search.search(workspace, question.question)
            sent = shown(found, kind)
            ok = passes(question, sent)
            mark = "GAP " if question.known_gap else ("PASS" if ok else "MISS")
            passed += ok and not question.known_gap
            print(f"{mark} [{question.project}] {question.question}")
            if skipped is not None:
                print(f"       no documents searched: {skipped}")
            for passage in found:
                cut = "" if passage in sent else f"cut (over {MAX_DOCUMENT_CHARS:,} characters): "
                print(f"       {cut}{passage.source} | {shown_title(passage.title)}")
    finally:
        await db.close()
    return passed


def _now() -> datetime:
    return datetime.now(UTC)


@asynccontextmanager
async def server_meaning(url: SecretStr) -> AsyncIterator[Meaning | None]:
    """The meaning model, reached as the dashboard reaches it (the meaning host, its saved token and key).

    The host is the tenant's meaning host (ADR-046), or our own server, as before, while it has none.
    """
    routes = await model_routes(url, laptop_db.LAPTOP_TENANT, f"https://{OUR_MODEL_HOST}", clock=_now)
    model_of = meaning_model(routes.embed)  # its name and size (ADR-046 slice 5); none until tested
    if routes.embed is None or model_of is None:  # pragma: no cover  # our server always does meaning
        yield None
        return
    switches = LaptopSwitches(
        url,
        load_plugins([]),
        lambda: {},
        _now,
        site=Site(origin="http://localhost:8765"),
        keyring=vault_key.load_keyring(),
    )
    model = model_client(routes.embed, switches, timeout_s=30.0, transport=None)
    try:
        yield Meaning(model, model_of)
    finally:
        await model.aclose()
        await switches.close()


@dataclass(frozen=True)
class Bundle:
    """Where the bundle's app container keeps what the dashboard reads (``tools.bundle_start``)."""

    data: Path = bundle_start.DATA
    secret_file: Path = bundle_start.SECRET_FILE
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)

    @property
    def config(self) -> Path:
        """The config folder (ADR-047 slice 2), inside the app data volume."""
        return self.data / bundle_start.CONFIG

    @property
    def vault_key(self) -> Path:
        """The vault master key, where ``bundle_start`` hands it to the dashboard."""
        return self.data / "keys" / "vault.key"

    def here(self) -> bool:
        """Whether this runs inside the bundle's app container (its database secret is there)."""
        return self.secret_file.is_file()

    def url(self) -> SecretStr:
        """The dashboard's own login to the bundle database; raises ``NotReadyError`` without the secret."""
        admin = bundle_start.admin_url(self.environ, bundle_start.read_secret(self.secret_file))
        return laptop_db.app_url(admin)


def bundle_hosts(config: Path) -> tuple[str | None, OwnAddresses]:
    """The start-up model hosts ``model-hosts.yaml`` gives the dashboard (none without the file).

    Read with the bundle's own reader (``config_folder.model_options``), so the fallback is the
    dashboard's; once the tenant has hosts (Customize, Models) they decide, as in the dashboard.
    """
    path = config / config_folder.MODEL_HOSTS
    if not path.is_file():
        return None, NO_OWN
    options = config_folder.model_options(path)
    given = dict(zip(options[::2], options[1::2], strict=False))  # pairs; the lone flags land as keys
    return given.get("--model-url"), OwnAddresses(
        given.get("--embed-url"), given.get("--search-url"), local_key="--model-key-local" in options
    )


async def _open_db(url: SecretStr) -> Database:
    return await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))


@asynccontextmanager
async def bundle_meaning(  # noqa: PLR0913  # the outside world is injectable for tests
    url: SecretStr,
    *,
    bundle: Bundle,
    routes_of: RoutesOf = model_routes,
    open_db: OpenDb = _open_db,
    transport: httpx.AsyncBaseTransport | None = None,
    tenant: UUID = laptop_db.LAPTOP_TENANT,
) -> AsyncIterator[Meaning | None]:
    """The live chat's meaning model inside the bundle: the meaning host, its slots opened from the vault.

    As the dashboard's ``_meaning``: no host, or one never tested, gives none (words only, said); an
    address the model client refuses gives none too. Only opens: nothing is saved.
    """
    model_url, own = bundle_hosts(bundle.config)
    routes = await routes_of(url, tenant, model_url, clock=_now, own=own)
    model_of = meaning_model(routes.embed)
    if routes.embed is None or model_of is None:
        print("knowledge_check: no tested meaning host here, so questions are searched by words only.")
        yield None
        return
    db = await open_db(url)
    try:
        slots = VaultSlots(db, vault_key.load_keyring(bundle.vault_key))
        try:
            model = model_client(routes.embed, slots, timeout_s=MEANING_TIMEOUT_S, transport=transport)
        except NetError:
            print("knowledge_check: the meaning host's address is refused; questions are searched by words.")
            yield None
            return
        try:
            yield Meaning(model, model_of)
        finally:
            await model.aclose()
    finally:
        await db.close()


def _not_run(reason: str) -> int:
    """Say why the check did not run (to the operator and in the log); always 1."""
    print(f"knowledge_check: {reason}.")
    say(get_logger("agentzaaheen.knowledge"), "knowledge_check_not_run", reason=reason)
    return 1


def utf8_out(stream: object) -> None:
    """Write ``stream`` as UTF-8 (a title may hold Arabic; Windows' console default cannot write it)."""
    if isinstance(stream, io.TextIOWrapper):
        stream.reconfigure(encoding="utf-8", errors="replace")


def main(
    argv: Sequence[str] | None = None,
    *,
    meaning_for: MeaningFor = server_meaning,
    bundle: Bundle | None = None,
) -> int:
    """Run the test set on the laptop's (``--server``: the bundle's) database; 0 at ``--min`` or more."""
    parser = argparse.ArgumentParser(prog="knowledge_check", description=__doc__.splitlines()[0])
    parser.add_argument("--questions", type=Path, help="the test set (default: the projects' or the Board's)")
    parser.add_argument("--knowledge", type=Path, help="the projects' document list")
    parser.add_argument("--board", action="store_true", help="the Board's questions over our own documents")
    parser.add_argument("--meaning", action="store_true", help="search by meaning too, as the chat does")
    parser.add_argument(
        "--server", action="store_true", help="inside the bundle's app container: its database, read only"
    )
    parser.add_argument("--min", type=int, required=True, help="the lowest score that passes")
    ns = parser.parse_args(argv)
    utf8_out(sys.stdout)
    bundle = bundle or Bundle()
    server = ns.server or bundle.here()
    if server:
        questions_file = bundle.config / (SERVER_BOARD_QUESTIONS if ns.board else SERVER_QUESTIONS)
        in_config = bundle.config / SERVER_LISTED
        listed_file: Path | None = ns.knowledge or (in_config if in_config.is_file() else None)
    else:
        questions_file = BOARD_QUESTIONS if ns.board else QUESTIONS
        listed_file = ns.knowledge or LISTED
    try:
        questions = load_questions(ns.questions or questions_file, board=ns.board)
        listed = knowledge_list(listed_file)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"knowledge_check: {exc}")
        return 1
    if server:
        try:
            url: SecretStr | None = bundle.url()
        except bundle_start.NotReadyError:
            return _not_run("the bundle's database secret is not here; run it inside the app container")

        def meaning_here(url: SecretStr) -> AbstractAsyncContextManager[Meaning | None]:
            return bundle_meaning(url, bundle=bundle)

        meaning_for = meaning_here
    else:
        url = asyncio.run(laptop_db.prepare())
    if url is None:
        print("knowledge_check: the laptop database is not running (uv run python -m tools.laptop_db up).")
        return 1
    scored = [q for q in questions if not q.known_gap]
    found_url = url
    by_meaning: list[bool] = []

    async def scoring() -> int:
        if not ns.meaning:
            return await score(found_url, questions, listed)
        async with meaning_for(found_url) as meaning:
            by_meaning.append(meaning is not None)
            return await score(found_url, questions, listed, meaning)

    passed = asyncio.run(scoring())
    how = "words and meaning" if any(by_meaning) else "words"
    say(
        get_logger("agentzaaheen.knowledge"),
        "knowledge_check_scored",
        count=passed,
        checked=len(scored),
        how=how,
        source=SERVER if server else LAPTOP,
    )
    print(f"score {passed}/{len(scored)} by {how} (pass mark {ns.min})")
    return 0 if passed >= ns.min else 1


if __name__ == "__main__":
    sys.exit(main())
