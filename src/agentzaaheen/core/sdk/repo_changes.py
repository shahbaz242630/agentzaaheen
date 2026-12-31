"""What reached a project's main branch between two commits, for its fact sheet (31 Dec 2026).

A code-hosting connector answers the small questions of :class:`ChangeSource`; the core works out from
them what changed (:mod:`agentzaaheen.core.api.fact_changes`). Titles and paths are written by people:
they are handed on as they are, and only :func:`~agentzaaheen.core.sdk.fact_sheet.quote_of` may put
them on a sheet.

:func:`kind_of` says which files a customer would notice: product documents, page files, and files that
hold only words (articles, translations). It goes by the path alone, one at a time, so whether a file
counts never depends on the other files; and no page is left out for a word in its path
("app/test-drive/page.tsx"): a file too many costs a line, one too few makes "nothing changed" false.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Literal, Protocol

from agentzaaheen.core.sdk.code_review import OpenPulls
from agentzaaheen.core.sdk.docs import is_doc
from agentzaaheen.core.sdk.repo_files import is_plain_path, is_secret_path, pick_documents

FileKind = Literal["document", "page", "html", "content"]
# ahead: only new commits on top. rewritten: the main branch no longer holds the earlier commit.
Moved = Literal["ahead", "rewritten"]

_PAGE_SUFFIXES = frozenset(
    {".tsx", ".jsx", ".ts", ".js", ".vue", ".svelte", ".astro", ".html", ".md", ".mdx"}
)
_MARKUP = frozenset({".vue", ".svelte", ".astro", ".html", ".tsx", ".jsx"})
_SHOWS = frozenset({".vue", ".svelte", ".astro", ".html", ".tsx", ".jsx", ".ts", ".js"})
_NOT_SHOWN = re.compile(
    r"(?:^|[-_./])(?:tests?|__tests__|specs?|stories|e2e|mocks?|fixtures?|dist|build|vendor|node_modules)"
    r"(?:[-_./]|$)",
    re.IGNORECASE,
)
# Frameworks that name the file of a page: Next.js "app/pricing/page.tsx", SvelteKit "routes/+page.svelte".
_NAMED_PAGE = re.compile(r"(?:^|/)(?:app/(?:.+/)?page|routes/(?:.+/)?\+page)\.\w+$", re.IGNORECASE)
_PAGES_FOLDER = re.compile(r"(?:^|/)(?:pages|views|screens)/", re.IGNORECASE)
# Never a page, by names that no address of a page can have: packages, and test files beside a page.
_NEVER_PAGE = re.compile(
    r"(?:^|/)(?:node_modules|__tests__|__mocks__)/|\.(?:test|spec|stories|story)\.\w+$", re.IGNORECASE
)
# Files that hold only words: articles in a folder for them, and the texts of an app in each language.
_TEXTS_FOLDER = re.compile(
    r"(?:^|/)_?(?:content|contents|posts|blogs?|articles|news|pages|views|screens)/", re.IGNORECASE
)
_LANGUAGE_FOLDER = re.compile(
    r"(?:^|/)(?:locales?|i18n|intl|langs?|languages?|messages|translations?)/", re.IGNORECASE
)


@dataclass(frozen=True)
class RepoTip:
    """The default branch and the commit it points at now."""

    branch: str
    commit: str


@dataclass(frozen=True)
class RepoCommit:
    """One commit: the first line of its message (untrusted) and when it was made."""

    commit: str
    title: str
    at: datetime
    parents: tuple[str, ...] = ()


@dataclass(frozen=True)
class MergedPull:
    """One merged pull request: its title (untrusted), when, and the commit it became."""

    number: int
    title: str
    merged_at: datetime
    commit: str | None


@dataclass(frozen=True)
class RepoHistory:
    """The commits between two, oldest first. ``total`` counts them all, listed or not.

    ``renames``: new path to old path, as far as the host said so. When there are more than are listed,
    the ones left out are in the middle: the oldest and the newest are always looked at.
    """

    moved: Moved
    commits: tuple[RepoCommit, ...]
    total: int
    renames: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ServicesRead:
    """The outside services our rules found at one commit, each with the files that show it.

    ``read``: how many files' text was looked at. ``capped``: more files could tell than were read, so a
    service that is not in ``found`` may still be used. ``unread``: those that were asked for and not given.
    """

    found: Mapping[str, tuple[str, ...]]
    read: int
    capped: bool
    unread: frozenset[str] = frozenset()


class ChangeSource(Protocol):
    """One repository, read-only. Every method raises ``SourceError`` only."""

    async def tip(self) -> RepoTip:
        """The default branch and its newest commit."""
        ...

    async def history(self, base: str, head: str) -> RepoHistory | None:
        """What is in ``head`` and not in ``base``; ``None``: the repository no longer has ``base``."""
        ...

    async def merged(self, branch: str) -> Sequence[MergedPull]:
        """Pull requests merged into ``branch``, the last updated first (one page)."""
        ...

    async def pull_of(self, commit: str, branch: str) -> MergedPull | None:
        """The pull request merged into ``branch`` that a commit came with; ``None``: there is none."""
        ...

    async def files(self, commit: str) -> Mapping[str, str] | None:
        """Every file at ``commit`` with the id of its content; ``None``: there is no such commit."""
        ...

    async def text(self, path: str, commit: str) -> str | None:
        """One file's text at ``commit``; ``None`` if it is not text, or the host does not give it."""
        ...

    async def services(self, commit: str) -> ServicesRead:
        """The outside services our rules find in the code at ``commit``."""
        ...

    async def open_pulls(self) -> OpenPulls:
        """The open pull requests, the last updated first."""
        ...


def short_id(text: str) -> str:
    """A short id that stays the same for the same text, and shows none of it."""
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def file_fact_id(path: str) -> str:
    """The id of the fact that says ``path`` changed, by the name it had **before**.

    So a claim that rests on a file finds what happened to that file on the sheet, whether it was changed,
    renamed or is gone, without reading anyone's words.
    """
    return f"changes.file.{short_id(path)}"


def kind_of(path: str, wanted: Sequence[str] = ()) -> FileKind | None:
    """What a customer would notice of ``path``, by its name; ``wanted``: the documents a person approved.

    ``document``: a product document. ``page``: a file that frameworks take for a page, or in a folder of
    pages. ``html``: any other .html file. ``content``: a file that holds only words. An entry of
    ``wanted`` is a file, or a folder ending in ``/``. Secret files never count.
    """
    if not is_plain_path(path) or is_secret_path(path):
        return None
    if _is_page(path):
        return "page"
    approved = any(path == entry or (entry.endswith("/") and path.startswith(entry)) for entry in wanted)
    if (approved and is_doc(path)) or pick_documents([path]):
        return "document"
    if _NEVER_PAGE.search(path):
        return None
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".html":
        return "html"
    texts = suffix in {".md", ".mdx"} and _TEXTS_FOLDER.search(path)
    return "content" if texts or (suffix == ".json" and _LANGUAGE_FOLDER.search(path)) else None


def shows_words(path: str) -> bool:
    """Whether the file is code that can put words before a visitor: a page, a part of one, or its data.

    Wider than a page on purpose: a "Soon" badge often stands in a component that several pages share.
    """
    file = PurePosixPath(path)
    return (
        is_plain_path(path)
        and not is_secret_path(path)
        and file.suffix.lower() in _SHOWS
        and (_is_page(path) or not _NOT_SHOWN.search(path))
    )


def _is_page(path: str) -> bool:
    file = PurePosixPath(path)
    if file.suffix.lower() not in _PAGE_SUFFIXES or _NEVER_PAGE.search(path):
        return False
    if _NAMED_PAGE.search(path):
        return True
    if file.suffix.lower() not in _MARKUP or file.name.startswith("_"):
        return False
    return _PAGES_FOLDER.search(path) is not None


__all__ = [
    "ChangeSource",
    "FileKind",
    "MergedPull",
    "RepoCommit",
    "RepoHistory",
    "RepoTip",
    "ServicesRead",
    "file_fact_id",
    "kind_of",
    "short_id",
    "shows_words",
]
