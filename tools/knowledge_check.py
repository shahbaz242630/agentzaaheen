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
"""

from __future__ import annotations

import argparse
import asyncio
import io
import sys
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import SecretStr

from agentzaaheen.core.auth import Site
from agentzaaheen.core.llm_gateway.meaning import Meaning
from agentzaaheen.core.policy.model_routes import meaning_model
from agentzaaheen.core.store import (
    CompanyRows,
    Database,
    DatabaseSettings,
    KnowledgeRows,
    Passage,
    WorkspaceRow,
    WorkspaceRows,
)
from tools import laptop_db, vault_key
from tools.dashboard import load_plugins
from tools.dashboard_knowledge import LaptopCompanyKnowledge, LaptopKnowledge, knowledge_list
from tools.dashboard_models import OUR_MODEL_HOST, model_client, model_routes
from tools.dashboard_switches import LaptopSwitches

QUESTIONS = Path("projects/knowledge-questions.yaml")
BOARD_QUESTIONS = Path("projects/company-questions.yaml")
LISTED = Path("projects/knowledge.yaml")
BOARD = "board"  # the project name a Board question is shown with
MeaningFor = Callable[[SecretStr], AbstractAsyncContextManager[Meaning | None]]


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
            if question.project == BOARD:
                found = await ours.search(question.question)
            else:
                found = [] if workspace is None else await search.search(workspace, question.question)
            ok = passes(question, found)
            mark = "GAP " if question.known_gap else ("PASS" if ok else "MISS")
            passed += ok and not question.known_gap
            print(f"{mark} [{question.project}] {question.question}")
            for passage in found:
                print(f"       {passage.source} | {passage.title[:70]}")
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


def utf8_out(stream: object) -> None:
    """Write ``stream`` as UTF-8 (a title may hold Arabic; Windows' console default cannot write it)."""
    if isinstance(stream, io.TextIOWrapper):
        stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: Sequence[str] | None = None, *, meaning_for: MeaningFor = server_meaning) -> int:
    """Run the test set against the laptop database; 0 if the score is at least ``--min``."""
    parser = argparse.ArgumentParser(prog="knowledge_check", description=__doc__.splitlines()[0])
    parser.add_argument("--questions", type=Path, help="the test set (default: the projects' or the Board's)")
    parser.add_argument("--knowledge", type=Path, default=LISTED)
    parser.add_argument("--board", action="store_true", help="the Board's questions over our own documents")
    parser.add_argument("--meaning", action="store_true", help="search by meaning too, as the chat does")
    parser.add_argument("--min", type=int, required=True, help="the lowest score that passes")
    ns = parser.parse_args(argv)
    utf8_out(sys.stdout)
    try:
        questions = load_questions(
            ns.questions or (BOARD_QUESTIONS if ns.board else QUESTIONS), board=ns.board
        )
        listed = knowledge_list(ns.knowledge)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"knowledge_check: {exc}")
        return 1
    url = asyncio.run(laptop_db.prepare())
    if url is None:
        print("knowledge_check: the laptop database is not running (uv run python -m tools.laptop_db up).")
        return 1
    scored = [q for q in questions if not q.known_gap]

    async def scoring() -> int:
        if not ns.meaning:
            return await score(url, questions, listed)
        async with meaning_for(url) as meaning:
            return await score(url, questions, listed, meaning)

    passed = asyncio.run(scoring())
    how = "words and meaning" if ns.meaning else "words"
    print(f"score {passed}/{len(scored)} by {how} (pass mark {ns.min})")
    return 0 if passed >= ns.min else 1


if __name__ == "__main__":
    sys.exit(main())
