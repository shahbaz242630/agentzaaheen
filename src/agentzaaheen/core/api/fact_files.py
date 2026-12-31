"""How two versions of a project's files differ, and which planned items went live (31 Dec 2026).

Pure code over file lists and file texts, so it can run on another thread: a repository may have 10,000
files. Only files whose content changed are looked at one by one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from agentzaaheen.core.sdk.repo_changes import kind_of, shows_words
from agentzaaheen.core.sdk.repo_profile import detect, pick_code, pick_manifests
from agentzaaheen.core.sdk.site_words import planned_names, site_words

_MARKUP = (".tsx", ".jsx", ".vue", ".svelte", ".astro", ".html")  # read before plain code files


@dataclass(frozen=True)
class Moves:
    """How two sets of files differ; ``renamed``: new path to old path."""

    added: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    renamed: tuple[tuple[str, str], ...] = ()

    @property
    def touched(self) -> frozenset[str]:
        """Every path that is new, gone, renamed or holds something else."""
        both = {path for pair in self.renamed for path in pair}
        return frozenset({*self.added, *self.changed, *self.removed, *both})


def moves(old: Mapping[str, str], new: Mapping[str, str], renames: Mapping[str, str]) -> Moves:
    """How two sets of files differ. A rename: the host said so, or one content under one new path."""
    added, removed = new.keys() - old.keys(), old.keys() - new.keys()
    pairs = {to: was for to, was in renames.items() if to in added and was in removed}
    left_by_blob: dict[str, list[str]] = {}
    for path in sorted(removed - set(pairs.values())):
        left_by_blob.setdefault(old[path], []).append(path)
    for path in sorted(added - set(pairs)):
        same = left_by_blob.get(new[path], [])
        if same:
            pairs[path] = same.pop(0)
    return Moves(
        added=tuple(sorted(added - set(pairs))),
        changed=tuple(sorted(p for p in old.keys() & new.keys() if old[p] != new[p])),
        removed=tuple(sorted(removed - set(pairs.values()))),
        renamed=tuple(sorted(pairs.items())),
    )


def product_moves(every: Moves, wanted: Sequence[str]) -> Moves:
    """The product documents and pages among ``every`` move (a file that became one counts as added)."""

    def counts(path: str) -> bool:
        return kind_of(path, wanted) is not None

    renamed = [(new, old) for new, old in every.renamed if counts(new) and counts(old)]
    came = [new for new, old in every.renamed if counts(new) and not counts(old)]
    went = [old for new, old in every.renamed if counts(old) and not counts(new)]
    return Moves(
        added=tuple(sorted([*(p for p in every.added if counts(p)), *came])),
        changed=tuple(p for p in every.changed if counts(p)),
        removed=tuple(sorted([*(p for p in every.removed if counts(p)), *went])),
        renamed=tuple(renamed),
    )


def after_moves(
    kept: Mapping[str, str], every: Moves, now: Mapping[str, str], wanted: Sequence[str]
) -> dict[str, str]:
    """The documents and pages now, from those kept before: only the files that moved are looked at."""
    files = {path: blob for path, blob in kept.items() if path in now}
    for path in every.touched:
        if path in now and kind_of(path, wanted) is not None:
            files[path] = now[path]
    return files


def may_tell(every: Moves) -> bool:
    """Whether any file that moved is one the rules look at to find an outside service."""
    return any(pick_manifests([p]) or pick_code([p]) or detect([p], {}) for p in every.touched)


def word_files(every: Moves) -> list[tuple[str | None, str | None]]:
    """The changed files that can show words to a visitor, as (path now, path before); markup first."""
    pairs: list[tuple[str | None, str | None]] = [
        *((new, old) for new, old in every.renamed),
        *((path, path) for path in every.changed),
        *((path, None) for path in every.added),
        *((None, path) for path in every.removed),
    ]
    shown = [pair for pair in pairs if any(path is not None and shows_words(path) for path in pair)]
    return sorted(shown, key=lambda pair: not (pair[0] or pair[1] or "").endswith(_MARKUP))


@dataclass(frozen=True)
class WordFile:
    """One changed file's text before and after (``""``: it was not there)."""

    path: str
    before: str
    after: str
    gone: bool = False


@dataclass(frozen=True)
class ItemChange:
    """One item whose "planned" mark came or went: its name, its file and what happened, in our words."""

    path: str
    name: str
    says: str


def planned_changes(files: Sequence[WordFile]) -> list[ItemChange]:
    """The items whose mark came or went, looking at all ``files`` together: an item may have moved."""
    was: dict[str, WordFile] = {}
    now: dict[str, WordFile] = {}
    for file in files:
        was |= {name: file for name in planned_names(site_words(file.before)) if name not in was}
        now |= {name: file for name in planned_names(site_words(file.after)) if name not in now}
    found: list[ItemChange] = []
    for name in was.keys() - now.keys():
        file = was[name]
        words = "is no longer in its file"
        if _anywhere(name, (f.after for f in files)):
            words = "is still there and no longer marked as planned"
        elif file.gone:
            words = "went with its file, which is gone"
        found.append(ItemChange(file.path, name, f"An item that was marked as planned {words}."))
    for name in now.keys() - was.keys():
        old = _anywhere(name, (f.before for f in files))
        words = "was there before without that mark" if old else "is new"
        says = f"An item is now marked as planned (not there yet): it {words}."
        found.append(ItemChange(now[name].path, name, says))
    return sorted(found, key=lambda one: (one.path, one.name))


def _anywhere(name: str, texts: Iterable[str]) -> bool:
    return any(name in text for text in texts)


__all__ = [
    "ItemChange",
    "Moves",
    "WordFile",
    "after_moves",
    "may_tell",
    "moves",
    "planned_changes",
    "product_moves",
    "word_files",
]
