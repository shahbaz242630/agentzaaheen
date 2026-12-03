"""Each project's product documents in the knowledge bank, on this laptop (ADR-037, F12 slice 1).

The local list ``projects/knowledge.yaml`` names, per project, the files (or
folders ending in ``/``) to read from its GitHub repository: customer-facing
documents only (READMEs, product briefs, website pages; Chairman, 29 Oct
2026). Nothing else in a repository is read. The repository is the one saved
for the workspace (``LaptopSwitches.repos_in_use``), never one the list names.

:class:`KnowledgeSync` reads the list at start and then every
``EVERY``: one call per repository for its file tree; a file is read again only
when its git blob id changed; a file no longer listed (or gone) loses its
passages. :class:`LaptopKnowledge` is the chat's search, behind the walls of
the workspace asked in.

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

from agentzaaheen.core.sdk import (
    SourceError,
    contains_secret,
    doc_pieces,
    get_logger,
    is_doc,
    is_plain_path,
    say,
)
from agentzaaheen.core.store import CompanyRows, KnowledgeRows, Passage, StoreError, WorkspaceRow
from agentzaaheen.plugins.connectors.github import GitHubDocs
from tools.dashboard_adding import with_github
from tools.dashboard_sources import ListNotUsableError

EVERY = timedelta(hours=6)
MAX_LISTED = 40  # entries per project
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
COMPANY_EVERY = timedelta(minutes=15)
MAX_COMPANY_LISTED = 40  # entries in our own list
MAX_COMPANY_FILES = 200  # files read, all entries together
MAX_COMPANY_BYTES = 300_000  # per file, as for a project's documents
MAX_SOURCE = 200  # characters in a kept path (the database's own limit)
ROOT = Path(__file__).resolve().parents[1]  # this repository's folder

# The repository each workspace reads, by its address.
Repos = Callable[[], Awaitable[Mapping[str, str]]]
# A workspace's passages, behind its walls (``LaptopSwitches.knowledge``).
Rows = Callable[[WorkspaceRow], Awaitable[KnowledgeRows]]
# Our own documents, for the Board only (``LaptopSwitches.company_knowledge``).
BoardRows = Callable[[], Awaitable[CompanyRows]]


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
        token: SecretStr,
        clock: Callable[[], datetime],
        transport: httpx.AsyncBaseTransport | None = None,
        every: timedelta = EVERY,
    ) -> None:
        self._listed = dict(listed)
        self._workspaces = workspaces
        self._repos = repos
        self._rows = rows
        self._token = token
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
        for workspace in self._workspaces():
            wanted = self._listed.get(workspace.slug)
            repo = repos.get(workspace.slug)
            if wanted is None or repo is None:
                continue
            try:
                await self._one(workspace, repo, wanted)
            except (SourceError, StoreError) as exc:
                say(self._log, "knowledge_sync_failed", workspace=workspace.slug, code=exc.code.value)
            except Exception as exc:  # noqa: BLE001  # one project's failure must never stop the others
                say(self._log, "knowledge_sync_crashed", workspace=workspace.slug, kind=type(exc).__name__)

    async def _one(self, workspace: WorkspaceRow, repo: str, wanted: tuple[str, ...]) -> None:
        rows = await self._rows(workspace)
        kept = await rows.known()

        async def read(http: object) -> tuple[int, int]:
            docs = GitHubDocs(http, repo)  # type: ignore[arg-type]  # a JsonClient
            found = await docs.listed(wanted)
            changed = pieces = 0
            for path, blob in found.found.items():
                if kept.get(path) == blob:
                    continue
                text = await docs.text(path, found.branch)
                cut = doc_pieces(path, text or "")
                await rows.replace(path, blob, [(p.title, p.body) for p in cut], at=self._clock())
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
                removed=gone,
            )
            return changed, gone

        await with_github(self._token, self._transport, read)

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


class LaptopKnowledge:
    """The chat's search: the passages of the one workspace asked in that best match the question.

    Each project's first listed document is its overview: its first passage leads every answer.
    """

    def __init__(self, rows: Rows, listed: Mapping[str, tuple[str, ...]] | None = None) -> None:
        self._rows = rows
        self._overview = {
            slug: entries[0] for slug, entries in (listed or {}).items() if not entries[0].endswith("/")
        }
        self._log = get_logger("agentzaaheen.knowledge")

    async def search(self, workspace: WorkspaceRow, question: str) -> list[Passage]:
        """Up to 3 passages; none (logged) if the database can't be read, so the chat still answers."""
        try:
            rows = await self._rows(workspace)
            return await rows.search(question, overview=self._overview.get(workspace.slug))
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

    def __init__(
        self,
        listed: Sequence[str],
        rows: BoardRows,
        *,
        clock: Callable[[], datetime],
        root: Path = ROOT,
        every: timedelta = COMPANY_EVERY,
    ) -> None:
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
        keep: set[str] = set()
        changed = pieces = held_back = 0
        for source, path in files.items():
            try:
                data = path.read_bytes()
            except OSError:
                unused += 1
                continue
            blob = blob_id(data)
            if kept.get(source) == blob:
                keep.add(source)
                continue
            text = data.decode("utf-8", errors="replace")
            if contains_secret(text):  # never kept, and any earlier copy goes
                held_back += 1
                continue
            cut = doc_pieces(source, text)
            await rows.replace(source, blob, [(p.title, p.body) for p in cut], at=self._clock())
            keep.add(source)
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

    def __init__(self, rows: BoardRows) -> None:
        self._rows = rows
        self._log = get_logger("agentzaaheen.knowledge")

    async def search(self, question: str) -> list[Passage]:
        """Up to 3 passages; none (logged) if the database can't be read, so the chat still answers."""
        try:
            return await (await self._rows()).search(question)
        except StoreError as exc:
            say(self._log, "company_docs_search_failed", code=exc.code.value)
            return []
