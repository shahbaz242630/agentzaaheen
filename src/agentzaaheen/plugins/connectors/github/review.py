"""One pull request or one file, read only when an agent asks (agent quality #3).

``GitHubCode`` reads, through the ``JsonReader`` the core hands it:

- ``pull_request(n)``: the pull request (its title, description, state and
  branches) and its changed files with their patches (``/pulls/{n}`` and
  ``/pulls/{n}/files``, one page of :data:`~agentzaaheen.core.sdk.code_review.MAX_PR_FILES`);
- ``file(path, ref)``: one file's text at a branch, tag or commit (the main
  branch when no ref is given).

Everything it hands on is written by people (anyone who can push or open a
pull request), so it is untrusted text, cut at the SDK's caps, and the shapes
say what was cut. A secret file (the SDK's list) is named in a pull request's
file list but its patch is never kept, and it is never read as a file.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import quote

from pydantic import ValidationError

from agentzaaheen.core.sdk import (
    MAX_FILE_BYTES,
    REPO_PATTERN,
    ChangedFile,
    CodeFileRead,
    JsonReader,
    PullRequestRead,
    SourceError,
    SourceErrorCode,
    is_plain_path,
    is_plain_ref,
    is_secret_path,
)
from agentzaaheen.core.sdk.code_review import (
    MAX_BODY_CHARS,
    MAX_CODE_CHARS,
    MAX_PATCH_CHARS,
    MAX_PATCHES_CHARS,
    MAX_PR_FILES,
    MAX_TITLE_CHARS,
)
from agentzaaheen.plugins.connectors.github import mapping
from agentzaaheen.plugins.connectors.github.files import decoded
from agentzaaheen.plugins.connectors.github.mapping import Json

_CHANGES = frozenset({"added", "removed", "modified", "renamed", "copied", "changed", "unchanged"})
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
NOT_SHOWN_BRANCH = "(a branch whose name is not shown)"


def _bad(what: str) -> SourceError:
    return SourceError(SourceErrorCode.BAD_RESPONSE, f"github sent an unusable {what}")


def _clean(text: str) -> str:
    """Written text with control characters (but not new lines or tabs) taken out."""
    return _CONTROL.sub("", text)


def _cut(text: str, limit: int) -> tuple[str, bool]:
    return (text, False) if len(text) <= limit else (text[:limit], True)


def _branch(found: Json, key: str) -> str:
    """The branch name a pull request names (``base`` or ``head``), or a fixed word when it is odd."""
    ref = mapping.obj(found.get(key), f"pull request {key}").get("ref")
    return ref if isinstance(ref, str) and is_plain_ref(ref) else NOT_SHOWN_BRANCH


class GitHubCode:
    """One repository's pull requests and files, one at a time, read-only."""

    def __init__(self, http: JsonReader, repo: str) -> None:
        name = repo.partition("/")[2]
        if not re.fullmatch(REPO_PATTERN, repo) or name in {".", ".."}:
            raise ValueError("the repository must be written owner/name")
        self._http = http
        self._repo = repo

    async def pull_request(self, number: int) -> PullRequestRead:
        """Pull request ``number``: what it says and every changed file's patch, within the caps."""
        where = f"/repos/{self._repo}/pulls/{number}"
        try:
            found = await self._http.get_json(where, {})
            listed = await self._http.get_json_list(f"{where}/files", {"per_page": str(MAX_PR_FILES)})
            raw = found.get("body")  # None when the pull request has no description
            body, body_cut = _cut(_clean(raw) if isinstance(raw, str) else "", MAX_BODY_CHARS)
            return PullRequestRead(
                repo=self._repo,
                number=number,
                title=_clean(mapping.text(found, "title"))[:MAX_TITLE_CHARS],
                body=body,
                body_cut=body_cut,
                state=_state(found),
                base=_branch(found, "base"),
                head=_branch(found, "head"),
                changed_files=mapping.count(found, "changed_files"),
                files=_files(mapping.objects(listed, "file list")),
            )
        except ValidationError:
            raise _bad("pull request").at(f"GET {where}") from None
        except SourceError as exc:
            exc.at(f"GET {where}")
            raise

    async def file(self, path: str, ref: str | None) -> CodeFileRead:
        """One file's text at ``ref`` (the main branch when ``None``); ``text`` is ``None`` if not text."""
        if not is_plain_path(path) or is_secret_path(path):
            raise ValueError("only a plain path that is not a secret file is read")
        if ref is not None and not is_plain_ref(ref):
            raise ValueError("the ref must be a plain branch, tag or commit name")
        where = f"/repos/{self._repo}/contents/{quote(path)}"
        try:
            found = await self._http.get_json(where, {} if ref is None else {"ref": ref})
            size = found.get("size")
            too_big = not isinstance(size, int) or isinstance(size, bool) or size > MAX_FILE_BYTES
            text = None if too_big or found.get("type") != "file" else decoded(found)
            kept, cut = _cut(text, MAX_CODE_CHARS) if text is not None else (None, False)
            return CodeFileRead(repo=self._repo, path=path, ref=ref, text=kept, cut=cut)
        except ValidationError:
            raise _bad("file").at(f"GET {where}") from None
        except SourceError as exc:
            exc.at(f"GET {where}")
            raise


def _state(found: Json) -> Literal["open", "closed", "merged"]:
    state = found.get("state")
    if state == "open":
        return "open"
    if state != "closed":
        raise _bad("pull request state")
    return "merged" if found.get("merged") is True else "closed"


def _files(entries: list[Json]) -> tuple[ChangedFile, ...]:
    """Each changed file with its patch, until the total patch cap is used up."""
    room = MAX_PATCHES_CHARS
    files: list[ChangedFile] = []
    for entry in entries[:MAX_PR_FILES]:
        path, change, patch = entry.get("filename"), entry.get("status"), entry.get("patch")
        if not isinstance(path, str) or not is_plain_path(path):
            continue  # a name we cannot pass on safely is left out, never repaired
        if not isinstance(change, str) or change not in _CHANGES:
            raise _bad("file change")
        shown: str | None = None
        cut = False
        why: Literal["secret", "binary_or_large", "over_total"] | None = None
        if is_secret_path(path):
            why = "secret"
        elif not isinstance(patch, str) or not patch:
            why = "binary_or_large"
        elif room <= 0:
            why = "over_total"
        else:
            shown, cut = _cut(_clean(patch), min(MAX_PATCH_CHARS, room))
            room -= len(shown)
        files.append(
            ChangedFile.model_validate(
                {
                    "path": path,
                    "change": change,
                    "additions": mapping.count(entry, "additions"),
                    "deletions": mapping.count(entry, "deletions"),
                    "patch": shown,
                    "cut": cut,
                    "why_no_patch": why,
                }
            )
        )
    return tuple(files)
