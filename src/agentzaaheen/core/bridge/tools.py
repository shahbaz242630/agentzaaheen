"""The Folder Bridge's named tools: list, read, search and walk for the index (ADR-SEC-012).

These are the only ways into a picked folder. None writes, deletes, renames or
runs anything. Each returns its result or a :class:`Refusal` with a code; a
problem is never raised to the caller.

Every read is checked again on the real path (``FolderRoot.resolve``), against
the deny-list on the long name, the limits, and the content secret scan. After
the file is opened, the open file must be the very file that was checked
(``os.fstat`` against ``os.stat``): one swapped for a link or another file in
between is refused.

The walk for the index never follows a link or junction, even one that stays
inside the folder: the listing shows them, the index leaves them out.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum

from agentzaaheen.core.bridge.codes import BridgeCode, Refusal
from agentzaaheen.core.bridge.deny import DenyList
from agentzaaheen.core.bridge.limits import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_FOLDERS,
    MAX_LISTED,
    MAX_READ_BYTES,
    SNIFF_BYTES,
    cut_text,
    online_only,
    text_encoding,
)
from agentzaaheen.core.bridge.paths import MAX_DEPTH, FolderRoot, name_code
from agentzaaheen.core.sdk import contains_secret

MAX_HITS = 50
MAX_QUERY_WORDS = 10
MAX_WORD_CHARS = 40
MAX_HIT_CHARS = 200
_WORD = re.compile(r"^\w+$")
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)


class EntryKind(StrEnum):
    """What a listed entry is."""

    FILE = "file"
    FOLDER = "folder"
    LINK_NOT_FOLLOWED = "link_not_followed"
    OTHER = "other"


@dataclass(frozen=True)
class Entry:
    """One entry of a listing. ``refused``: why it would not be read (``None``: it may be)."""

    name: str
    kind: EntryKind
    size: int | None = None
    refused: BridgeCode | None = None


@dataclass(frozen=True)
class Listing:
    """A folder's entries, sorted by name; ``cut``: there were more than :data:`MAX_LISTED`."""

    folder: str
    entries: tuple[Entry, ...]
    cut: bool


@dataclass(frozen=True)
class TextFile:
    """A file's text (its long name inside the folder); ``cut``: only its start is here."""

    name: str
    text: str
    cut: bool


@dataclass(frozen=True)
class Hit:
    """A line holding every searched word."""

    name: str
    line: int
    text: str


@dataclass(frozen=True)
class Search:
    """The lines found; ``cut``: there were more than :data:`MAX_HITS`."""

    hits: tuple[Hit, ...]
    cut: bool


@dataclass
class WalkTally:
    """What a walk found, in counts only (the folder's status is made from these)."""

    indexed: int = 0
    blocked: int = 0
    too_big: int = 0
    binary: int = 0
    online_only: int = 0
    unreadable: int = 0
    links_not_followed: int = 0
    too_deep: int = 0
    cut: bool = False
    _kinds: dict[BridgeCode, str] = field(
        default_factory=lambda: {
            BridgeCode.BLOCKED_NAME: "blocked",
            BridgeCode.SECRET_IN_FILE: "blocked",
            BridgeCode.TOO_BIG: "too_big",
            BridgeCode.BINARY: "binary",
            BridgeCode.ONLINE_ONLY: "online_only",
        },
        repr=False,
    )

    def refused(self, code: BridgeCode) -> None:
        """Count one file that was not read."""
        kind = self._kinds.get(code, "unreadable")
        setattr(self, kind, getattr(self, kind) + 1)


def _open(path: str) -> int:
    """Open ``path`` to read (a seam the tests use to swap the file in between)."""
    return os.open(path, _OPEN_FLAGS)


def _read_up_to(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    left = limit
    while left > 0:
        chunk = os.read(fd, min(left, 64 * 1024))
        if not chunk:
            break
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def _stat(path: str) -> os.stat_result | Refusal:
    try:
        return os.stat(path)
    except FileNotFoundError:
        return Refusal(BridgeCode.NOT_FOUND)
    except OSError:
        return Refusal(BridgeCode.UNREADABLE)


def _checked_bytes(real: str, before: os.stat_result) -> bytes | Refusal:
    try:
        fd = _open(real)
    except OSError:
        return Refusal(BridgeCode.UNREADABLE)
    try:
        after = os.fstat(fd)
        if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino) or not stat.S_ISREG(after.st_mode):
            return Refusal(BridgeCode.CHANGED_WHILE_READING)
        return _read_up_to(fd, MAX_FILE_BYTES + 1)
    except OSError:
        return Refusal(BridgeCode.UNREADABLE)
    finally:
        os.close(fd)


def _decode(data: bytes) -> str | Refusal:
    encoding = text_encoding(data[:SNIFF_BYTES])
    if encoding is None:
        return Refusal(BridgeCode.BINARY)
    try:
        return data.decode(encoding)
    except UnicodeDecodeError:
        return Refusal(BridgeCode.BINARY)


def read_text(  # noqa: PLR0911  # one return per rule
    root: FolderRoot, relative: str, deny: DenyList, *, max_bytes: int = MAX_READ_BYTES
) -> TextFile | Refusal:
    """The text of the file ``relative`` inside ``root`` (at most ``max_bytes``), or why not."""
    if deny.blocked(relative):  # judged on the asked name first: never even says whether it exists
        return Refusal(BridgeCode.BLOCKED_NAME)
    real = root.resolve(relative)
    if isinstance(real, Refusal):
        return real
    name = root.relative_name(real)
    if root.depth(real) > MAX_DEPTH:
        return Refusal(BridgeCode.TOO_DEEP)
    if deny.blocked(name):  # and on the long name it really is (a short name or a link inside)
        return Refusal(BridgeCode.BLOCKED_NAME)
    before = _stat(real)
    if isinstance(before, Refusal):
        return before
    if not stat.S_ISREG(before.st_mode):
        return Refusal(BridgeCode.NOT_A_FILE)
    if online_only(before):
        return Refusal(BridgeCode.ONLINE_ONLY)
    if before.st_size > MAX_FILE_BYTES:
        return Refusal(BridgeCode.TOO_BIG)
    data = _checked_bytes(real, before)
    if isinstance(data, Refusal):
        return data
    if len(data) > MAX_FILE_BYTES:  # it grew after the size was read
        return Refusal(BridgeCode.TOO_BIG)
    text = _decode(data)
    if isinstance(text, Refusal):
        return text
    if contains_secret(text):
        return Refusal(BridgeCode.SECRET_IN_FILE)
    shown, cut = cut_text(text, max_bytes)
    return TextFile(name=name, text=shown, cut=cut)


def _is_link(entry: os.DirEntry[str]) -> bool:
    return entry.is_symlink() or entry.is_junction()


def _entry(  # noqa: PLR0911  # one return per kind of entry
    root: FolderRoot, child: str, entry: os.DirEntry[str], deny: DenyList
) -> Entry:
    code = name_code(entry.name)
    if code is not None:
        return Entry(entry.name, EntryKind.OTHER, refused=code)
    blocked = BridgeCode.BLOCKED_NAME if deny.blocked(child) else None
    if _is_link(entry):
        target = root.resolve(child)
        if isinstance(target, Refusal):
            return Entry(entry.name, EntryKind.LINK_NOT_FOLLOWED, refused=target.code)
        # A link that stays inside: listed as what it leads to; the index still never follows it.
        kind = EntryKind.FOLDER if os.path.isdir(target) else EntryKind.FILE
        if blocked is None and deny.blocked(root.relative_name(target)):
            blocked = BridgeCode.BLOCKED_NAME
        return Entry(entry.name, kind, refused=blocked)
    try:
        if entry.is_dir(follow_symlinks=False):
            return Entry(entry.name, EntryKind.FOLDER, refused=blocked)
        if not entry.is_file(follow_symlinks=False):
            return Entry(entry.name, EntryKind.OTHER, refused=blocked)
        info = entry.stat(follow_symlinks=False)
    except OSError:
        return Entry(entry.name, EntryKind.OTHER, refused=BridgeCode.UNREADABLE)
    if blocked is None and online_only(info):
        blocked = BridgeCode.ONLINE_ONLY
    elif blocked is None and info.st_size > MAX_FILE_BYTES:
        blocked = BridgeCode.TOO_BIG
    return Entry(entry.name, EntryKind.FILE, size=info.st_size, refused=blocked)


def _child(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def _sorted_entries(real: str) -> list[os.DirEntry[str]] | Refusal:
    try:
        with os.scandir(real) as found:
            return sorted(found, key=lambda e: e.name.casefold())
    except OSError:
        return Refusal(BridgeCode.UNREADABLE)


def list_dir(root: FolderRoot, relative: str, deny: DenyList) -> Listing | Refusal:
    """The entries of the folder ``relative`` inside ``root`` ("" for the folder itself), or why not."""
    real = root.resolve(relative)
    if isinstance(real, Refusal):
        return real
    name = root.relative_name(real)
    if deny.blocked(name):
        return Refusal(BridgeCode.BLOCKED_NAME)
    if not os.path.isdir(real):
        return Refusal(BridgeCode.NOT_A_FOLDER)
    found = _sorted_entries(real)
    if isinstance(found, Refusal):
        return found
    entries = tuple(_entry(root, _child(name, e.name), e, deny) for e in found[:MAX_LISTED])
    return Listing(folder=name, entries=entries, cut=len(found) > MAX_LISTED)


def walk_for_index(root: FolderRoot, deny: DenyList, tally: WalkTally) -> Iterator[TextFile]:  # noqa: PLR0912  # one branch per kind of entry and limit
    """Every readable text file in ``root`` (up to 1 MB each), counting the rest in ``tally``.

    Stops after :data:`MAX_FILES` files (``tally.cut``); never goes deeper than
    :data:`MAX_DEPTH`; never follows a link or junction.
    """
    stack: list[tuple[str, str, int]] = [(root.path, "", 0)]
    seen = 0
    folders = 0
    while stack:
        folder, name, depth = stack.pop()
        folders += 1
        if folders > MAX_FOLDERS:
            tally.cut = True
            return
        found = _sorted_entries(folder)
        if isinstance(found, Refusal):
            tally.unreadable += 1
            continue
        for entry in reversed(found):
            child = _child(name, entry.name)
            if name_code(entry.name) is not None:
                tally.unreadable += 1
            elif _is_link(entry):
                tally.links_not_followed += 1
            elif deny.blocked(child):
                tally.blocked += 1
            elif entry.is_dir(follow_symlinks=False):
                if depth + 1 < MAX_DEPTH:
                    stack.append((entry.path, child, depth + 1))
                else:
                    tally.too_deep += 1
            elif entry.is_file(follow_symlinks=False):
                seen += 1
                if seen > MAX_FILES:
                    tally.cut = True
                    return
                read = read_text(root, child, deny, max_bytes=MAX_FILE_BYTES)
                if isinstance(read, Refusal):
                    tally.refused(read.code)
                    continue
                tally.indexed += 1
                yield read


def query_words(query: str) -> tuple[str, ...] | Refusal:
    """The words of a search: one to ten plain words, each at most 40 characters."""
    words = tuple(query.split())
    if not 1 <= len(words) <= MAX_QUERY_WORDS:
        return Refusal(BridgeCode.BAD_QUERY)
    if any(len(w) > MAX_WORD_CHARS or not _WORD.match(w) for w in words):
        return Refusal(BridgeCode.BAD_QUERY)
    return tuple(w.casefold() for w in words)


def search_words(root: FolderRoot, deny: DenyList, query: str) -> Search | Refusal:
    """Lines holding every word of ``query``, in readable files only (blocked files are never searched).

    This reads the folder directly; slice 1b searches the laptop's word index the same way.
    """
    words = query_words(query)
    if isinstance(words, Refusal):
        return words
    hits: list[Hit] = []
    for found in walk_for_index(root, deny, WalkTally()):
        for number, line in enumerate(found.text.splitlines(), start=1):
            folded = line.casefold()
            if all(w in folded for w in words):
                if len(hits) == MAX_HITS:
                    return Search(hits=tuple(hits), cut=True)
                hits.append(Hit(name=found.name, line=number, text=line.strip()[:MAX_HIT_CHARS]))
    return Search(hits=tuple(hits), cut=False)
