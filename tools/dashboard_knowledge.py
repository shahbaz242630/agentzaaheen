"""Each project's product documents in the knowledge bank, on this laptop (ADR-037, F12 slice 1).

The local list ``projects/knowledge.yaml`` names, per project, the files (or
folders ending in ``/``) to read from its GitHub repository: customer-facing
documents only (READMEs, product briefs, website pages; Chairman, 29 Oct
2026). Nothing else in a repository is read. The repository is never one the
list names: with a GitHub connection made for the workspace on Customize,
Connectors it is that connection's repository, read with its key from the
vault; otherwise the one saved for the workspace
(``LaptopSwitches.repos_in_use``), read with the key given at start
(``tools.dashboard_github_keys``, G25). A workspace with neither is skipped,
and the log says to connect GitHub.

:class:`KnowledgeSync` reads the list at start and then every
``EVERY`` (and at once when a connection changes, :meth:`KnowledgeSync.wake`,
so a GitHub connected on the page is read with no restart): one call per
repository for its file tree; a file is read again only
when its git blob id changed; a file no longer listed (or gone) loses its
passages. :class:`LaptopKnowledge` is the chat's search, behind the walls of
the workspace asked in.

A project set up on its page (migration 0078) needs no entry there: the documents a person
approved in its setup are read instead of the list's.

Example ``projects/knowledge.yaml``::

    zaaheen: [README.md, site/src/pages/products.astro]
    sandoq-kin: [README.md, Vault_BRD_v1.0.md]

Our own documents, for the Board's chat only (F12 slice 2), come from this
laptop, not GitHub: the local list ``projects/company-knowledge.yaml`` names
files (or folders ending in ``/``, read with every folder inside) under this
repository's folder; the Chairman chose the foundation documents and the
handoffs (3 Dec 2026). :class:`CompanySync` reads them at start and then every
``COMPANY_EVERY`` (they change every session); a file is read again only when
its bytes changed. A file holding anything that looks like a key, token or
password is never kept. :class:`LaptopCompanyKnowledge` is the Board's search.

Example ``projects/company-knowledge.yaml``::

    - docs/05-DECISIONS.md
    - docs/handoffs/phases/

Meaning search (F12 slice 3): given a :class:`~agentzaaheen.core.llm_gateway.meaning.Meaning`,
both jobs also keep each passage's meaning from the meaning host's model, and both
searches look by meaning as well as by words. A document read before (or while the model
could not be reached) is read again until its passages have their meanings. In a round
where the model stops answering, no more meanings are asked for: documents are still kept
(found by words) and the next round tries again. A chat question waits at most
``QUESTION_WAIT_S`` for its meaning; without it the search is by words, as before.

ADR-046 slice 5: passages whose meaning came from another model (or another size) are not
read again here: ``tools.dashboard_reembed`` re-reads them a few at a time. With ``allowed``,
documents go to the meaning host only while it may have them, asked once a round.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import yaml
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway.meaning import Meaning
from agentzaaheen.core.sdk import (
    SourceError,
    contains_secret,
    doc_pieces,
    get_logger,
    is_doc,
    is_plain_path,
    kept_id,
    say,
)
from agentzaaheen.core.store import CompanyRows, KnowledgeRows, Passage, StoreError, WorkspaceRow
from agentzaaheen.plugins.connectors.github import GitHubDocs
from tools.dashboard_adding import with_github
from tools.dashboard_github_keys import GitHubKeys
from tools.dashboard_sources import ListNotUsableError

EVERY = timedelta(hours=6)
MAX_LISTED = 40  # entries per project
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
COMPANY_EVERY = timedelta(minutes=15)
MAX_COMPANY_LISTED = 40  # entries in our own list
MAX_COMPANY_FILES = 200  # files read, all entries together
MAX_COMPANY_BYTES = 300_000  # per file, as for a project's documents
MAX_SOURCE = 200  # characters in a kept path (the database's own limit)
QUESTION_WAIT_S = 5.0  # longest a chat question waits for its meaning (about 0.5 s when the model is free)
ROOT = Path(__file__).resolve().parents[1]  # this repository's folder

# The repository each workspace reads, by its address.
Repos = Callable[[], Awaitable[Mapping[str, str]]]
# A workspace's passages, behind its walls (``LaptopSwitches.knowledge``).
Rows = Callable[[WorkspaceRow], Awaitable[KnowledgeRows]]
# Our own documents, for the Board only (``LaptopSwitches.company_knowledge``).
BoardRows = Callable[[], Awaitable[CompanyRows]]


# The documents approved in a workspace's setup (0078), ``None`` when none is approved: they come before
# the local list, so a new project needs no entry in it.
Approved = Callable[[WorkspaceRow], Awaitable[tuple[str, ...] | None]]

# Whether documents may go to the meaning host right now (``LiveGate`` in real use; ADR-046).
Gate = Callable[[], Awaitable[bool]]


class RoundMeanings:
    """The meanings asked for in one round: after the first failure, no more until the next round.

    With ``allowed``, documents go to the meaning host only while it says so, asked once a round.
    """

    def __init__(self, meaning: Meaning | None, allowed: Gate | None = None) -> None:
        self._meaning = meaning
        self._allowed = allowed
        self.by = meaning.name if meaning is not None else None
        self.down = meaning is None
        self.meant = 0  # passages given a meaning this round

    async def of(self, pieces: Sequence[tuple[str, str]]) -> list[list[float]] | None:
        """Each passage's meaning, or ``None`` (none asked for once the model has failed this round)."""
        if self.down or self._meaning is None:
            return None
        if self._allowed is not None:
            open_now, self._allowed = await self._allowed(), None  # asked once a round
            if not open_now:
                say(get_logger("agentzaaheen.knowledge"), "meaning_documents_closed")
                self.down = True
                return None
        found = await self._meaning.of_passages(pieces)
        if found is None:
            self.down = True
            return None
        self.meant += len(found)
        return found


class KnowledgeListError(ValueError):
    """The local list could not be used; the message says why in plain words."""


def knowledge_list(path: Path | None) -> dict[str, tuple[str, ...]]:
    """Project address → listed entries, from the local list (none given: empty). Refuses a bad list."""
    if path is None:
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise KnowledgeListError(f"{path} could not be read ({type(exc).__name__})") from None
    if not isinstance(loaded, dict):
        raise KnowledgeListError(f"{path} must map each project to a list of files")
    listed: dict[str, tuple[str, ...]] = {}
    for slug, entries in loaded.items():
        if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
            raise KnowledgeListError(f"{path}: {slug!r} is not a project address")
        if not isinstance(entries, list) or not entries or len(entries) > MAX_LISTED:
            raise KnowledgeListError(f"{path}: {slug} needs a list of 1 to {MAX_LISTED} files")
        for entry in entries:
            if not isinstance(entry, str) or not is_plain_path(entry.rstrip("/")):
                raise KnowledgeListError(f"{path}: {slug} lists {entry!r}, which is not a plain path")
        listed[slug] = tuple(entries)
    return listed


def knowledge_settings(path: Path | None) -> dict[str, tuple[str, ...]]:
    """The list given with ``--knowledge`` (empty without one); a broken list is said and raised."""
    log = get_logger("agentzaaheen.settings")
    try:
        listed = knowledge_list(path)
    except KnowledgeListError as exc:
        print(f"dashboard: {exc}.")
        say(log, "settings_refused", setting="knowledge")
        raise ListNotUsableError from None
    if path is not None:
        say(log, "settings_loaded", setting="knowledge", entries=len(listed))
    return listed


class KnowledgeSync:
    """Keeps each listed project's documents in its knowledge: at start, then every ``EVERY``."""

    def __init__(  # noqa: PLR0913  # the list, where repositories and rows come from, GitHub, the time
        self,
        listed: Mapping[str, tuple[str, ...]],
        workspaces: Callable[[], Sequence[WorkspaceRow]],
        repos: Repos,
        rows: Rows,
        *,
        keys: GitHubKeys,
        clock: Callable[[], datetime],
        approved: Approved | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        every: timedelta = EVERY,
        meaning: Meaning | None = None,
        allowed: Gate | None = None,
    ) -> None:
        self._meaning = meaning
        self._allowed = allowed
        self._listed = dict(listed)
        self._approved = approved
        self._workspaces = workspaces
        self._repos = repos
        self._rows = rows
        self._keys = keys
        self._woken = asyncio.Event()
        self._clock = clock
        self._transport = transport
        self._every_s = every.total_seconds()
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.knowledge")

    async def sync(self) -> None:
        """One round over every listed workspace; a failure in one is logged and the rest go on."""
        try:
            repos = await self._repos()
        except StoreError as exc:
            say(self._log, "knowledge_sync_failed", workspace="all", code=exc.code.value)
            return
        meanings = RoundMeanings(self._meaning, self._allowed)
        for workspace in self._workspaces():
            try:
                wanted = await wanted_documents(workspace, self._listed, self._approved)
                if wanted is None:
                    continue
                read = await self._keys.for_workspace(
                    workspace, repos.get(workspace.slug), use="product documents"
                )
                if read is None or read.repo is None:
                    continue  # not connected (said by the keys), or no repository saved for it
                await self._one(workspace, read.key, read.repo, wanted, meanings)
            except (SourceError, StoreError) as exc:
                say(self._log, "knowledge_sync_failed", workspace=workspace.slug, code=exc.code.value)
            except Exception as exc:  # noqa: BLE001  # one project's failure must never stop the others
                say(self._log, "knowledge_sync_crashed", workspace=workspace.slug, kind=type(exc).__name__)

    async def _one(
        self,
        workspace: WorkspaceRow,
        key: SecretStr,
        repo: str,
        wanted: tuple[str, ...],
        meanings: RoundMeanings,
    ) -> None:
        rows = await self._rows(workspace)
        kept = await rows.known()
        # Only documents read while the model was down; other models' meanings are the re-reading job's.
        redo = await rows.unread() if meanings.by is not None else set()
        meant_before = meanings.meant

        async def docs_read(http: object) -> tuple[int, int]:
            docs = GitHubDocs(http, repo)  # type: ignore[arg-type]  # a JsonClient
            found = await docs.listed(wanted)
            changed = pieces = 0
            for path, git_blob in found.found.items():
                blob = kept_id(git_blob)  # a new way of cutting documents reads them all again
                same = kept.get(path) == blob
                if same and (path not in redo or meanings.down):
                    continue
                text = await docs.text(path, found.branch)
                cut = [(p.title, p.body) for p in doc_pieces(path, text or "")]
                meant = await meanings.of(cut)
                if same and meant is None:  # unchanged, and still no meaning to add
                    continue
                by = meanings.by if meant is not None else None
                await rows.replace(path, blob, cut, at=self._clock(), meanings=meant, meant_by=by)
                changed, pieces = changed + 1, pieces + len(cut)
            gone = await rows.drop([path for path in kept if path not in found.found])
            if found.missing:
                say(self._log, "knowledge_missing", workspace=workspace.slug, entries=len(found.missing))
            say(
                self._log,
                "knowledge_synced",
                workspace=workspace.slug,
                entries=len(found.found),
                changes=changed,
                count=pieces,
                meant=meanings.meant - meant_before,
                removed=gone,
            )
            return changed, gone

        await with_github(key, self._transport, docs_read)

    async def start(self) -> None:
        """Start the rounds (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop the rounds."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def wake(self) -> None:
        """Read again now rather than at the next round (a connection changed on the page)."""
        self._woken.set()

    async def _run(self) -> None:
        while True:
            self._woken.clear()
            await self.sync()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._woken.wait(), self._every_s)


async def wanted_documents(
    workspace: WorkspaceRow, listed: Mapping[str, tuple[str, ...]], approved: Approved | None
) -> tuple[str, ...] | None:
    """The documents to read for a workspace: those approved in its setup, else the local list's."""
    chosen = None if approved is None else await approved(workspace)
    return listed.get(workspace.slug) if chosen is None else chosen


class LaptopKnowledge:
    """The chat's search: the passages of the one workspace asked in that best match the question.

    Each project's first listed document is its overview: its first passage answers a question with no
    telling words ("what is this for?"). A question nothing matches gets no passages.
    """

    def __init__(
        self,
        rows: Rows,
        listed: Mapping[str, tuple[str, ...]] | None = None,
        *,
        meaning: Meaning | None = None,
        approved: Approved | None = None,
    ) -> None:
        self._rows = rows
        self._meaning = meaning
        self._listed = dict(listed or {})
        self._approved = approved
        self._log = get_logger("agentzaaheen.knowledge")

    async def search(self, workspace: WorkspaceRow, question: str) -> list[Passage]:
        """Up to 3 matching passages; none (logged) if the database can't be read: the chat still answers."""
        meaning, by = await _question_meaning(self._meaning, question)
        try:
            documents = await wanted_documents(workspace, self._listed, self._approved)
            overview = documents[0] if documents and not documents[0].endswith("/") else None
            rows = await self._rows(workspace)
            return await rows.search(question, overview=overview, meaning=meaning, meant_by=by)
        except StoreError as exc:
            say(self._log, "knowledge_search_failed", workspace=workspace.slug, code=exc.code.value)
            return []


def company_list(path: Path | None) -> tuple[str, ...]:
    """Our own listed files and folders (none given: none). Refuses a bad list, saying why."""
    if path is None:
        return ()
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise KnowledgeListError(f"{path} could not be read ({type(exc).__name__})") from None
    if not isinstance(loaded, list) or not loaded or len(loaded) > MAX_COMPANY_LISTED:
        raise KnowledgeListError(f"{path} must be a list of 1 to {MAX_COMPANY_LISTED} files or folders")
    for entry in loaded:
        if not isinstance(entry, str) or not is_plain_path(entry.rstrip("/")):
            raise KnowledgeListError(f"{path} lists {entry!r}, which is not a plain path")
    return tuple(loaded)


def company_settings(path: Path | None) -> tuple[str, ...]:
    """The list given with ``--company-knowledge`` (none without one); a broken list is said and raised."""
    log = get_logger("agentzaaheen.settings")
    try:
        listed = company_list(path)
    except KnowledgeListError as exc:
        print(f"dashboard: {exc}.")
        say(log, "settings_refused", setting="company knowledge")
        raise ListNotUsableError from None
    if path is not None:
        say(log, "settings_loaded", setting="company knowledge", entries=len(listed))
    return listed


def blob_id(data: bytes) -> str:
    """The id git gives these bytes (so an unchanged file is known without reading it again)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def company_files(root: Path, listed: Sequence[str]) -> tuple[dict[str, Path], int]:
    """Each listed document under ``root`` by its path there, and how many listed ones could not be used.

    A file must be a document (``.md``, ``.mdx``, ``.txt``, ``.astro``), not a link, inside ``root``
    once every link is followed, at most ``MAX_COMPANY_BYTES``; names starting ``_`` (templates) are
    skipped in folders. At most ``MAX_COMPANY_FILES`` are kept; the rest count as not used.
    """
    home = root.resolve()
    found: dict[str, Path] = {}
    unused = 0
    for entry in listed:
        place = root / entry.rstrip("/")
        if entry.endswith("/"):
            inside = sorted(place.rglob("*")) if place.is_dir() and not place.is_symlink() else []
            candidates = [f for f in inside if f.is_file() and not f.name.startswith("_")]
            unused += not candidates
        else:
            candidates = [place]
        for path in candidates:
            source = _usable(home, path)
            if source is None or len(found) >= MAX_COMPANY_FILES:
                unused += 1
            else:
                found.setdefault(source, path)
    return found, unused


def _usable(home: Path, path: Path) -> str | None:
    """``path``'s plain path under ``home`` if it may be read, else ``None``."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_COMPANY_BYTES:
            return None
        real = path.resolve(strict=True)
    except OSError:
        return None
    if not real.is_relative_to(home):
        return None
    source = real.relative_to(home).as_posix()
    if len(source) > MAX_SOURCE or not is_plain_path(source) or not is_doc(source):
        return None
    return source


class CompanySync:
    """Keeps our own listed documents in the Board's knowledge: at start, then every ``COMPANY_EVERY``."""

    def __init__(  # noqa: PLR0913  # the list, the rows, the time, where, how often, the meaning model, its gate
        self,
        listed: Sequence[str],
        rows: BoardRows,
        *,
        clock: Callable[[], datetime],
        root: Path = ROOT,
        every: timedelta = COMPANY_EVERY,
        meaning: Meaning | None = None,
        allowed: Gate | None = None,
    ) -> None:
        self._meaning = meaning
        self._allowed = allowed
        self._listed = tuple(listed)
        self._rows = rows
        self._clock = clock
        self._root = root
        self._every_s = every.total_seconds()
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.knowledge")

    async def sync(self) -> None:
        """One round; a failure is logged, and the next round tries again."""
        try:
            await self._round()
        except StoreError as exc:
            say(self._log, "company_docs_failed", code=exc.code.value)
        except Exception as exc:  # noqa: BLE001  # the dashboard must keep running; the next round retries
            say(self._log, "company_docs_crashed", kind=type(exc).__name__)

    async def _round(self) -> None:
        files, unused = company_files(self._root, self._listed)
        rows = await self._rows()
        kept = await rows.known()
        meanings = RoundMeanings(self._meaning, self._allowed)
        # Only documents read while the model was down; other models' meanings are the re-reading job's.
        redo = await rows.unread() if meanings.by is not None else set()
        keep: set[str] = set()
        changed = pieces = held_back = 0
        for source, path in files.items():
            try:
                data = path.read_bytes()
            except OSError:
                unused += 1
                continue
            blob = kept_id(blob_id(data))  # a new way of cutting documents reads them all again
            same = kept.get(source) == blob
            if same and (source not in redo or meanings.down):
                keep.add(source)
                continue
            text = data.decode("utf-8", errors="replace")
            if contains_secret(text):  # never kept, and any earlier copy goes
                held_back += 1
                continue
            cut = [(p.title, p.body) for p in doc_pieces(source, text)]
            meant = await meanings.of(cut)
            keep.add(source)
            if same and meant is None:  # unchanged, and still no meaning to add
                continue
            by = meanings.by if meant is not None else None
            await rows.replace(source, blob, cut, at=self._clock(), meanings=meant, meant_by=by)
            changed, pieces = changed + 1, pieces + len(cut)
        gone = await rows.drop([source for source in kept if source not in keep])
        if unused:
            say(self._log, "company_docs_missing", entries=unused)
        if held_back:
            say(self._log, "company_docs_secret", entries=held_back)
        say(
            self._log,
            "company_docs_synced",
            entries=len(keep),
            changes=changed,
            count=pieces,
            meant=meanings.meant,
            removed=gone,
        )

    async def start(self) -> None:
        """Start the rounds (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop the rounds."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        while True:
            await self.sync()
            await asyncio.sleep(self._every_s)


class LaptopCompanyKnowledge:
    """The Board's search over our own documents (no project's chat is given this)."""

    def __init__(self, rows: BoardRows, *, meaning: Meaning | None = None) -> None:
        self._rows = rows
        self._meaning = meaning
        self._log = get_logger("agentzaaheen.knowledge")

    async def search(self, question: str) -> list[Passage]:
        """Up to 3 passages; none (logged) if the database can't be read, so the chat still answers."""
        meaning, by = await _question_meaning(self._meaning, question)
        try:
            return await (await self._rows()).search(question, meaning=meaning, meant_by=by)
        except StoreError as exc:
            say(self._log, "company_docs_search_failed", code=exc.code.value)
            return []


async def _question_meaning(
    meaning: Meaning | None, question: str, wait_s: float = QUESTION_WAIT_S
) -> tuple[list[float] | None, str | None]:
    """The question's meaning and its model's name; both ``None`` without one (search by words only).

    A chat never waits more than ``wait_s`` for it: a busy or stuck model means words only, said.
    """
    if meaning is None:
        return None, None
    try:
        async with asyncio.timeout(wait_s):
            found = await meaning.of_question(question)
    except TimeoutError:
        say(get_logger("agentzaaheen.knowledge"), "meaning_unavailable", kind="question", code="net.timeout")
        return None, None
    return (found, meaning.name) if found is not None else (None, None)
