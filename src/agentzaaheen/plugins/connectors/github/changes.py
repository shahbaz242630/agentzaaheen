"""What reached the main branch between two commits, for a project's fact sheet (31 Dec 2026).

``GitHubChanges`` answers the SDK's :class:`~agentzaaheen.core.sdk.repo_changes.ChangeSource` through
the ``JsonReader`` the core hands it, always at a **commit**, never at a branch that may move between
two calls:

- ``tip()``: the default branch and its newest commit (two small calls: the cheap look each hour);
- ``history(base, head)``: ``/compare``, at most :data:`MAX_PAGES` pages: the first, then the newest
  ones. A base GitHub no longer has (404) is ``None``, never "nothing changed"; a rewritten branch is
  said to be one;
- ``merged(branch)`` and ``pull_of(commit, branch)``: pull requests merged into exactly that branch;
- ``files(commit)``: every file with its blob id (read once per commit); ``text(path, commit)``: one file;
- ``services(commit)``: the providers the SDK's rules find, the files that show each, and whether there
  were more files to look at than were read; ``open_pulls()``: the open pull requests.

Long lists are taken apart on another thread: a repository of 10,000 files must not make the dashboard wait.

Titles, first lines of commit messages and paths are written by people, so they are untrusted: they are
put on one line and cut here, and the core cleans them before anything is kept. No body, no name of a
person and no patch is ever kept.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from urllib.parse import quote

from agentzaaheen.core.sdk import (
    MAX_CODE_BYTES,
    MAX_MANIFEST_BYTES,
    REPO_PATTERN,
    JsonReader,
    SourceError,
    SourceErrorCode,
    detect,
    is_plain_path,
    is_secret_path,
    pick_code,
    pick_manifests,
)
from agentzaaheen.core.sdk.code_review import MAX_TITLE_CHARS, OpenPulls
from agentzaaheen.core.sdk.repo_changes import MergedPull, RepoCommit, RepoHistory, RepoTip, ServicesRead
from agentzaaheen.core.sdk.repo_profile import MAX_CODE_FILES, MAX_MANIFESTS
from agentzaaheen.plugins.connectors.github import mapping
from agentzaaheen.plugins.connectors.github.files import AT_ONCE, blob_ids, decoded
from agentzaaheen.plugins.connectors.github.mapping import Json
from agentzaaheen.plugins.connectors.github.review import GitHubCode

COMMITS_PER_PAGE = 100
MAX_PAGES = 3  # of one comparison: 300 commits; more are counted, not listed
PULLS_PER_PAGE = 50
NOT_FOUND = 404
MAX_WORKFLOWS = 6  # the SDK's own cap on workflow files read (``pick_manifests``)
_NOT_GIVEN = frozenset({SourceErrorCode.BAD_RESPONSE, SourceErrorCode.TOO_MUCH_DATA})
_COMMIT = re.compile(r"[0-9a-f]{40}")


def _bad(what: str) -> SourceError:
    return SourceError(SourceErrorCode.BAD_RESPONSE, f"github sent an unusable {what}")


def _commit_id(commit: str) -> str:
    if not _COMMIT.fullmatch(commit):
        raise ValueError("a commit is named by its full id")
    return commit


class GitHubChanges:
    """One repository's changes, read-only."""

    def __init__(self, http: JsonReader, repo: str) -> None:
        if not re.fullmatch(REPO_PATTERN, repo) or repo.partition("/")[2] in {".", ".."}:
            raise ValueError("the repository must be written owner/name")
        self._http = http
        self._repo = repo
        self._root = f"/repos/{repo}"
        self._trees: dict[str, dict[str, tuple[int, str]]] = {}  # by commit: a commit never changes

    async def tip(self) -> RepoTip:
        """The default branch and its newest commit."""
        branch = mapping.branch(await self._get(self._root, {}), "default_branch")
        found = await self._get(f"{self._root}/git/ref/heads/{quote(branch)}", {})
        return RepoTip(branch, mapping.commit(mapping.obj(found.get("object"), "branch"), "sha"))

    async def history(self, base: str, head: str) -> RepoHistory | None:
        """What is in ``head`` and not in ``base``, oldest first; ``None``: ``base`` is gone."""
        where = f"{self._root}/compare/{_commit_id(base)}...{_commit_id(head)}"
        first = await self._page(where, 1)
        if first is None:
            return None
        status = mapping.text(first, "status")
        if status not in {"ahead", "behind", "diverged", "identical"}:
            raise _bad("comparison")
        commits, total = _commits(first), mapping.count(first, "total_commits")
        last = -(-total // COMMITS_PER_PAGE)
        for number in range(max(2, last - MAX_PAGES + 2), last + 1):
            page = await self._page(where, number)
            if page is None:
                raise _bad("comparison")  # it had this commit a moment ago
            commits += _commits(page)
        return RepoHistory(
            moved="rewritten" if status in {"behind", "diverged"} else "ahead",
            commits=tuple(commits),
            total=max(total, len(commits)),
            renames=_renames(
                mapping.objects(first.get("files") or [], "file list")
            ),  # on the first page only
        )

    async def _page(self, where: str, number: int) -> Json | None:
        return await self._found(where, {"per_page": str(COMMITS_PER_PAGE), "page": str(number)})

    async def merged(self, branch: str) -> Sequence[MergedPull]:
        """Pull requests merged into ``branch``, the last updated first, one page."""
        query = {"state": "closed", "base": branch, "sort": "updated", "direction": "desc",
                 "per_page": str(PULLS_PER_PAGE)}  # fmt: skip
        found = await self._list(f"{self._root}/pulls", query)
        return [pull for item in found if (pull := _merged(item, branch)) is not None]

    async def pull_of(self, commit: str, branch: str) -> MergedPull | None:
        """The pull request merged into ``branch`` that ``commit`` came with, if any."""
        found = await self._list(f"{self._root}/commits/{_commit_id(commit)}/pulls", {"per_page": "10"})
        return next((pull for item in found if (pull := _merged(item, branch)) is not None), None)

    async def files(self, commit: str) -> Mapping[str, str] | None:
        """Every file at ``commit`` with its blob id; ``None`` if GitHub has no such commit."""
        entries = await self._tree(commit)
        return None if entries is None else {path: blob for path, (_size, blob) in entries.items()}

    async def _tree(self, commit: str) -> dict[str, tuple[int, str]] | None:
        """Every file's size and blob id at ``commit``, read once."""
        if commit not in self._trees:
            tree = await self._found(f"{self._root}/git/trees/{_commit_id(commit)}", {"recursive": "1"})
            if tree is None:
                return None
            if tree.get("truncated") is not False:
                raise SourceError(SourceErrorCode.TOO_MUCH_DATA, "github cut the file list short")
            entries = mapping.objects(tree.get("tree"), "file tree")
            self._trees[commit] = await asyncio.to_thread(blob_ids, entries)
        return self._trees[commit]

    async def text(self, path: str, commit: str) -> str | None:
        """One file's text at ``commit``; ``None`` if it is not UTF-8 text, or GitHub does not give it.

        GitHub gives no content for a file over 1 MB, and asking again would not change that. A failure that
        passes (GitHub is down, asks to slow down, refuses the key) is raised.
        """
        where = f"{self._root}/contents/{quote(path)}"
        try:
            return decoded(await self._get(where, {"ref": _commit_id(commit)}))
        except SourceError as exc:
            if exc.status == NOT_FOUND or exc.code in _NOT_GIVEN:
                return None
            raise

    async def services(self, commit: str) -> ServicesRead:
        """The providers found at exactly ``commit``, and whether more files could tell than were read."""
        entries = await self._tree(commit)
        if entries is None:
            raise SourceError(SourceErrorCode.UNAVAILABLE, "github does not have this commit")
        paths, manifests, code, capped = await asyncio.to_thread(_picked, entries)
        limit = asyncio.Semaphore(AT_ONCE)

        async def one(path: str) -> str | None:
            async with limit:
                return await self.text(path, commit)

        wanted = [*manifests, *code]
        read = await asyncio.gather(*(one(path) for path in wanted))
        texts = {path: text for path, text in zip(wanted, read, strict=True) if text is not None}
        found = await asyncio.to_thread(detect, paths, texts)
        shown = {p.id: tuple(dict.fromkeys(e.partition(": ")[0] for e in p.evidence)) for p in found}
        unread = frozenset(wanted) - texts.keys()
        return ServicesRead(found=shown, read=len(texts), capped=capped or bool(unread), unread=unread)

    async def open_pulls(self) -> OpenPulls:
        """The open pull requests, the last updated first."""
        return await GitHubCode(self._http, self._repo).open_pulls()

    async def _get(self, path: str, params: Mapping[str, str]) -> Json:
        try:
            return await self._http.get_json(path, params)
        except SourceError as exc:
            exc.at(f"GET {path}")
            raise

    async def _found(self, path: str, params: Mapping[str, str]) -> Json | None:
        """The answer, or ``None`` when GitHub has no such commit."""
        try:
            return await self._get(path, params)
        except SourceError as exc:
            if exc.status == NOT_FOUND:
                return None
            raise

    async def _list(self, path: str, params: Mapping[str, str]) -> list[Json]:
        try:
            return mapping.objects(await self._http.get_json_list(path, params), "list")
        except SourceError as exc:
            exc.at(f"GET {path}")
            raise


def _picked(entries: Mapping[str, tuple[int, str]]) -> tuple[list[str], list[str], list[str], bool]:
    """The paths, the manifests and code files to read, and whether files were left out that could tell."""
    paths = [path for path in entries if not is_secret_path(path)]
    manifests = pick_manifests([p for p in paths if entries[p][0] <= MAX_MANIFEST_BYTES])
    picked = pick_code([p for p in paths if entries[p][0] <= MAX_CODE_BYTES])
    full = len(manifests) >= MAX_MANIFESTS or len(picked) >= MAX_CODE_FILES
    workflows = sum(p.startswith(".github/workflows/") for p in manifests)
    too_big = pick_manifests([p for p in paths if entries[p][0] > MAX_MANIFEST_BYTES])
    too_big += pick_code([p for p in paths if entries[p][0] > MAX_CODE_BYTES])
    code = [p for p in picked if p not in manifests]
    return paths, manifests, code, full or workflows >= MAX_WORKFLOWS or bool(too_big)


def _line(text: str) -> str:
    """The first line people wrote, cut."""
    return next((part.strip() for part in text.splitlines() if part.strip()), "")[:MAX_TITLE_CHARS]


def _commits(page: Json) -> list[RepoCommit]:
    return [_commit(item) for item in mapping.objects(page.get("commits"), "list of commits")]


def _commit(item: Json) -> RepoCommit:
    about = mapping.obj(item.get("commit"), "commit")
    message = about.get("message")
    return RepoCommit(
        commit=mapping.commit(item, "sha"),
        title=_line(message) if isinstance(message, str) else "",
        at=mapping.time(mapping.obj(about.get("committer"), "commit"), "date"),
        parents=tuple(mapping.commit(p, "sha") for p in mapping.objects(item.get("parents"), "commit")),
    )


def _merged(item: Json, branch: str) -> MergedPull | None:
    """A pull request that was merged into ``branch``; ``None`` for one that was not, or not there."""
    if item.get("merged_at") is None or mapping.obj(item.get("base"), "pull request").get("ref") != branch:
        return None
    return MergedPull(
        number=mapping.count(item, "number"),
        title=_line(mapping.text(item, "title")),
        merged_at=mapping.time(item, "merged_at"),
        commit=None if item.get("merge_commit_sha") is None else mapping.commit(item, "merge_commit_sha"),
    )


def _renames(entries: Sequence[Json]) -> dict[str, str]:
    """New path to old path, for the files GitHub says were renamed."""
    found: dict[str, str] = {}
    for entry in entries:
        new, old = entry.get("filename"), entry.get("previous_filename")
        if entry.get("status") != "renamed" or not isinstance(new, str) or not isinstance(old, str):
            continue
        if is_plain_path(new) and is_plain_path(old):
            found[new] = old
    return found
