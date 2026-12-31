"""What reached the main branch between two commits, for a project's fact sheet (31 Dec 2026).

``GitHubChanges`` answers the SDK's :class:`~agentzaaheen.core.sdk.repo_changes.ChangeSource` through
the ``JsonReader`` the core hands it, always at a **commit**, never at a branch that may move between
two calls:

- ``tip()``: the default branch and its newest commit (two small calls: the cheap look each hour);
- ``history(base, head)``: ``/compare``, at most :data:`MAX_PAGES` pages: the first, then the newest
  ones. A base GitHub no longer has (404) is ``None``, never "nothing changed"; a rewritten branch is
  said to be one;
- ``merged(branch)`` and ``pull_of(commit)``: merged pull requests, by list and by commit;
- ``files(commit)``: every file with its blob id; ``text(path, commit)``: one file;
- ``services(tip, now)``: the providers the SDK's rules find; ``open_pulls()``: the open ones.

Titles, first lines of commit messages and paths are written by people, so they are untrusted: they are
put on one line and cut here, and the core cleans them before anything is kept. No body, no name of a
person and no patch is ever kept.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from urllib.parse import quote

from agentzaaheen.core.sdk import (
    REPO_PATTERN,
    JsonReader,
    SourceError,
    SourceErrorCode,
    is_plain_path,
)
from agentzaaheen.core.sdk.code_review import MAX_TITLE_CHARS, OpenPulls
from agentzaaheen.core.sdk.repo_changes import MergedPull, RepoCommit, RepoHistory, RepoTip
from agentzaaheen.core.sdk.repo_profile import Provider
from agentzaaheen.plugins.connectors.github import mapping
from agentzaaheen.plugins.connectors.github.files import GitHubProfile, Head, blob_ids, decoded
from agentzaaheen.plugins.connectors.github.mapping import Json
from agentzaaheen.plugins.connectors.github.review import GitHubCode

COMMITS_PER_PAGE = 100
MAX_PAGES = 3  # of one comparison: 300 commits; more are counted, not listed
PULLS_PER_PAGE = 50
NOT_FOUND = 404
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
        return [pull for item in found if (pull := _merged(item)) is not None]

    async def pull_of(self, commit: str) -> MergedPull | None:
        """The merged pull request ``commit`` came with, if any."""
        found = await self._list(f"{self._root}/commits/{_commit_id(commit)}/pulls", {"per_page": "10"})
        return next((pull for item in found if (pull := _merged(item)) is not None), None)

    async def files(self, commit: str) -> Mapping[str, str] | None:
        """Every file at ``commit`` with its blob id; ``None`` if GitHub has no such commit."""
        tree = await self._found(f"{self._root}/git/trees/{_commit_id(commit)}", {"recursive": "1"})
        if tree is None:
            return None
        if tree.get("truncated") is not False:
            raise SourceError(SourceErrorCode.TOO_MUCH_DATA, "github cut the file list short")
        entries = blob_ids(mapping.objects(tree.get("tree"), "file tree"))
        return {path: blob for path, (_size, blob) in entries.items()}

    async def text(self, path: str, commit: str) -> str | None:
        """One file's text at ``commit``, or ``None`` if it is not UTF-8 text."""
        where = f"{self._root}/contents/{quote(path)}"
        return decoded(await self._get(where, {"ref": _commit_id(commit)}))

    async def services(self, tip: RepoTip, now: datetime) -> Sequence[Provider]:
        """The providers found at exactly ``tip``'s commit."""
        head = Head(branch=_commit_id(tip.commit), changed_at=None)
        return (await GitHubProfile(self._http, self._repo).profile(head, now=now)).providers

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


def _merged(item: Json) -> MergedPull | None:
    """A closed pull request that was merged; ``None`` for one closed without merging."""
    if item.get("merged_at") is None:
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
