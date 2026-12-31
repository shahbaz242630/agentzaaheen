"""Two commits of a project's main branch compared, part by part, as facts (31 Dec 2026).

The parts are commits with their pull requests, product documents and pages, the outside services the
code uses, and the marks of planned items. Each starts from its own mark and is read on its own, in
its own time: one that fails, or takes too long, is "not known", with why, and stays where it was; the
others are kept. Every list is cut, and what was cut is counted.

**A part is not held up by single files.** One that the host does not give, or that is past
:data:`MAX_READ`, counts as not read: the part says how many and of which kind, and goes on. What such a
file changed is never told: the next check starts after it.

A sentence that denies something ("no document changed", "no longer find") stands only on what was looked
at, and says how much that was. Of planned items it is only said what the rules see and saw, never that one
is live, nor that none is. Titles, first lines of commit messages, paths and the names of planned
items are people's words: they are only ever quotes.

:mod:`~agentzaaheen.core.api.fact_changes` decides whether there is anything to compare.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from agentzaaheen.core.api.fact_checkpoint import (
    RULES,
    SOURCE,
    Changes,
    Checkpoint,
    HoldsCustomer,
    Mark,
    change_fact,
    few_enough,
    many,
    tracked,
)
from agentzaaheen.core.api.fact_files import (
    Moves,
    WordFile,
    after_moves,
    may_tell,
    moves,
    planned_changes,
    product_moves,
    word_files,
)
from agentzaaheen.core.api.fact_history import commit_facts
from agentzaaheen.core.api.facts import time_text
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, explain
from agentzaaheen.core.sdk.fact_sheet import Fact, Quote, QuoteKind, SheetReason, quote_of
from agentzaaheen.core.sdk.repo_changes import (
    ChangeSource,
    FileKind,
    RepoTip,
    ServicesRead,
    file_fact_id,
    kind_of,
    short_id,
)
from agentzaaheen.core.sdk.repo_profile import PROVIDERS

MAX_FILES = 25
MAX_PLANNED = 12
MAX_READ = 20  # changed files whose words are compared, before and after
TOO_SLOW = "net.timeout"
_KIND_WORDS: Mapping[FileKind, str] = {
    "document": "product document",
    "page": "page file of the site or app",
    "html": "web page file (.html)",
    "content": "content file (an article or an app's texts)",
}
_COUNTS_AS = (
    "approved and product documents, page files, .html, .md or .mdx in content folders, .json in language "
    "folders"
)
_NAMES = {rule.id: rule.name for rule in PROVIDERS}


@dataclass(frozen=True)
class _Told:
    """What one part says; ``done``: its mark moves to the newest commit."""

    facts: list[Fact]
    done: bool = True


class Comparison:
    """One comparison with the newest commit, part by part."""

    def __init__(  # noqa: PLR0913, PLR0917  # as what_changed
        self,
        source: ChangeSource,
        base: Checkpoint,
        tip: RepoTip,
        now: datetime,
        holds_customer: HoldsCustomer,
        wanted: Sequence[str] | None,
        within_s: float | None = None,
    ) -> None:
        self._source = source
        self._base = base
        self._tip = tip
        self._now = now
        self._holds_customer = holds_customer
        self._wanted = None if wanted is None else tuple(wanted)
        self._within_s = within_s  # each part has its own time, so a slow one takes none of the others'
        self._renames: Mapping[str, str] = {}
        self._diffs: dict[str, Moves | None] = {}
        # What the next check needs, as far as this one got.
        self._kept: dict[str, object] = {}

    async def run(self) -> Changes:
        """Every part, and how far each of them got."""
        parts: tuple[tuple[str, str, str, Callable[[], Awaitable[_Told]]], ...] = (
            ("commits", "main", "Which commits and pull requests reached the main branch", self._commits),
            ("documents", "files", "Whether documents, pages or content changed", self._documents),
            ("services", "services", "Whether the code uses other services now", self._services),
            ("planned", "planned", "Whether the marks of planned items came or went", self._planned),
        )
        facts: list[Fact] = []
        reached: dict[str, object] = {"branch": self._tip.branch}
        for part, name, what, read in parts:
            mark = self._base.marks[part]
            told, kept = _Told([]), dict(self._kept)
            if mark.commit != self._tip.commit:
                try:
                    async with asyncio.timeout(self._within_s):
                        told = await read()
                except (SourceError, TimeoutError) as exc:
                    code = exc.reason_code if isinstance(exc, SourceError) else TOO_SLOW
                    said = explain(code, vendor=SOURCE).what
                    says = f"{what} since {time_text(mark.checked_at)} is not known. {said}"
                    told = _Told([self._say(name, says, weight=0, reason=code)], done=False)
                    self._kept = kept  # of a part that did not finish, nothing is kept
            elif part == "commits":  # nothing was pushed: another part still catches up
                since = time_text(mark.checked_at)
                says = f"Nothing changed on the main branch since {since}; what was not read before follows."
                told = _Told([self._say(name, says, weight=0)])
            facts += told.facts
            if told.done:
                reached[part] = Mark(commit=self._tip.commit, checked_at=self._now)
        return Changes(tuple(facts), self._base.model_copy(update=reached | self._kept))

    def _say(self, name: str, says: str, *quotes: Quote, weight: int = 1, reason: str | None = None) -> Fact:
        return change_fact(name, says, self._now, *quotes, weight=weight, reason=reason)

    def _quote(self, kind: QuoteKind, text: str) -> Quote:
        return quote_of(kind, text, self._holds_customer)

    def _more(self, name: str, left: int, one: str, more: str | None = None) -> list[Fact]:
        """What a cut list left out, counted; nothing when it was not cut."""
        if left <= 0:
            return []
        words = many(left, f"more {one}", more and f"more {more}")
        return [self._say(f"more.{name}", f"{words} not listed.")]

    async def _commits(self) -> _Told:
        mark = self._base.commits
        facts, self._renames = await commit_facts(self._source, mark, self._tip, self._now, self._quote)
        return _Told(facts)

    async def _diff(self, commit: str) -> Moves | None:
        """How every file differs between ``commit`` and the newest; ``None``: ``commit`` is gone."""
        if commit not in self._diffs:
            after = await self._after()
            before = await self._source.files(commit)
            renames = self._renames if commit == self._base.commits.commit else {}
            self._diffs[commit] = (
                None if before is None else await asyncio.to_thread(moves, before, after, renames)
            )
        return self._diffs[commit]

    async def _after(self) -> Mapping[str, str]:
        files = await self._source.files(self._tip.commit)
        if files is None:
            raise SourceError(SourceErrorCode.UNAVAILABLE, "the newest commit is not there yet")
        return files

    # ---- product documents and pages

    async def _documents(self) -> _Told:
        mark, kept = self._base.documents, self._base.files
        since = time_text(mark.checked_at)
        wanted = self._wanted
        if wanted is None:
            says = (
                f"Whether documents or pages changed since {since} is not known: which documents a person "
                "approved for this project could not be read."
            )
            return _Told([self._say("files", says, weight=0, reason="store.failed")], done=False)
        after = await self._after()
        every = await self._diff(mark.commit)
        same_list = kept is not None and self._base.wanted == wanted
        if every is not None and kept is not None and same_list:
            now = await asyncio.to_thread(after_moves, kept, every, after, wanted)
        else:
            now = await asyncio.to_thread(tracked, after, wanted)
        self._kept |= {"files": few_enough(now), "wanted": wanted}
        if every is not None:
            found = await asyncio.to_thread(product_moves, every, wanted)
        elif kept is not None and same_list:  # the commit is gone: compared with what was kept of it
            found = await asyncio.to_thread(moves, kept, now, {})
        else:
            says = (
                f"Which documents or pages changed since {since} is not known: the commit checked then is no "
                "longer in the repository, and what it held was not kept."
            )
            return _Told([self._say("files", says, weight=0, reason=SheetReason.HISTORY_GONE)])
        return _Told(await asyncio.to_thread(self._file_facts, found, wanted, len(now), since))

    def _file_facts(self, found: Moves, wanted: Sequence[str], total: int, since: str) -> list[Fact]:
        # Its earlier name, its name now, what happened. Quotes are made only for the rows that are listed.
        rows = [(old, new, "was renamed or moved") for new, old in found.renamed]
        for paths, words in (
            (found.added, "was added"),
            (found.removed, "is no longer in the repository"),
            (found.changed, "was changed"),
        ):
            rows += [(path, path, words) for path in paths]
        if not rows:
            says = (
                f"No product document, page or content file was added, changed or removed since {since}: all "
                f"files were compared, and {total} count as one ({_COUNTS_AS})."
            )
            return [self._say("files", says, weight=2)]
        facts = []
        for before, path, words in rows[:MAX_FILES]:
            quotes = [self._quote(QuoteKind.FILE, path)]
            if before != path:
                quotes.append(self._quote(QuoteKind.OLD_FILE, before))
            kind = kind_of(path, wanted) or "document"
            name = file_fact_id(before).removeprefix("changes.")
            facts.append(self._say(name, f"A {_KIND_WORDS[kind]} {words}.", *quotes))
        kinds = _kinds(kind_of(path, wanted) for _, path, _ in rows[MAX_FILES:])
        left = len(rows) - MAX_FILES
        if left > 0:
            facts.append(self._say("more.files", f"{many(left, 'more changed file')} not listed: {kinds}."))
        return facts

    # ---- outside services the code uses

    async def _services(self) -> _Told:
        mark = self._base.services
        every = await self._diff(mark.commit)
        settled = not self._base.unsettled
        if every is not None and settled and not await asyncio.to_thread(may_tell, every):
            since = time_text(mark.checked_at)
            says = f"Our rules find the same outside services as at {since}: no file they look at changed."
            return _Told([self._say("services", says, weight=2)])
        now = await self._source.services(self._tip.commit)
        before = await self._services_before(gone=every is None)
        if before is None:
            self._kept |= {"found": dict(now.found), "capped": now.capped, "rules": RULES,
                           "unsettled": bool(now.unread)}  # fmt: skip
            says = (
                "Whether the code uses other services now is not known: the commit checked before is no "
                "longer in the repository, and what was found in it was not kept."
            )
            return _Told([self._say("services", says, reason=SheetReason.HISTORY_GONE)])
        touched = None if every is None else every.touched

        def certain(shown_by: Sequence[str], *, whole: bool) -> bool:
            """Whether the difference is in the code, not in which files were read.

            ``whole``: the read that did not find it looked at every file that could tell.
            """
            if now.unread & set(shown_by):  # it was not given this time: that is not "gone"
                return False
            return whole or (touched is not None and all(_touched(p, touched) for p in shown_by))

        new = [one for one in _NAMES if one in now.found and one not in before.found]
        lost = [one for one in _NAMES if one in before.found and one not in now.found]
        doubtful = [one for one in new if not certain(now.found[one], whole=not before.capped)]
        kept_on = [one for one in lost if not certain(before.found[one], whole=not now.capped)]
        # A doubt stays until a read of every file that could tell: till then nothing is "the same".
        shows = {path for found in (now.found, before.found) for paths in found.values() for path in paths}
        doubt = bool(doubtful or kept_on or now.unread & shows)
        unsettled = now.capped and (doubt or self._base.unsettled)
        self._kept |= {
            "unsettled": unsettled,
            "found": dict(now.found) | {one: before.found[one] for one in kept_on},
            "capped": now.capped,
            "rules": RULES,
        }
        facts = [
            self._say(
                f"service.{one}", f"Our rules now find {_NAMES[one]} in the code; before, they did not."
            )
            for one in new
            if one not in doubtful
        ]
        read = many(now.read, "file")
        facts += [
            self._say(
                f"service.{one}",
                f"Our rules no longer find {_NAMES[one]} in the {read} they read; before, they did.",
            )
            for one in lost
            if one not in kept_on
        ]
        return _Told([*facts, *self._services_rest(facts, [*doubtful, *kept_on], now, unsettled=unsettled)])

    async def _services_before(self, *, gone: bool) -> ServicesRead | None:
        """What our rules of today found at the last check: kept, or read again at that commit."""
        base = self._base
        if base.found is not None and base.rules == RULES:
            return ServicesRead(base.found, 0, base.capped)
        return None if gone else await self._source.services(base.services.commit)

    def _services_rest(
        self, facts: Sequence[Fact], doubtful: Sequence[str], now: ServicesRead, *, unsettled: bool
    ) -> list[Fact]:
        """What can be said of all the other services: how much was read, or that it is not known."""
        looked = f"our rules read {many(now.read, 'file')}"
        if doubtful:
            says = (
                f"Whether the code uses {many(len(doubtful), 'more service')} or fewer now is not known: "
                f"{looked}, and not every file that could tell was read both times."
            )
            return [self._say("services", says, reason=SheetReason.TOO_MANY)]
        if unsettled:
            says = (
                f"Whether the code uses other services now is not known: {looked}, and a file that could "
                "tell was not read, now or at an earlier check."
            )
            return [self._say("services", says, reason=SheetReason.PARTLY_READ)]
        if facts:
            return []
        since = time_text(self._base.services.checked_at)
        more = ", and there are more that could tell" if now.capped or self._base.capped else ""
        says = f"The outside services found in the code are the same as at {since}: {looked}{more}."
        return [self._say("services", says, weight=2)]

    # ---- the marks of planned items

    async def _planned(self) -> _Told:
        """Where our rules see a mark such as "Soon" now and did not before, or the other way round.

        Nothing is said when nothing was seen: what the rules cannot see is one fixed line for the reader
        (:data:`~agentzaaheen.core.sdk.fact_view.CAUTIONS`).
        """
        mark = self._base.planned
        every = await self._diff(mark.commit)
        if every is None:
            says = (
                "Whether the marks of planned items came or went is not known: the commit checked before is "
                "no longer in the repository."
            )
            return _Told([self._say("planned", says, reason=SheetReason.HISTORY_GONE)])
        pairs = await asyncio.to_thread(word_files, every)
        files: list[WordFile] = []
        unread = pairs[MAX_READ:]
        for new, old in pairs[:MAX_READ]:
            after = "" if new is None else await self._source.text(new, self._tip.commit)
            before = "" if old is None else await self._source.text(old, mark.commit)
            if after is None or before is None:
                unread.append((new, old))
            else:
                files.append(WordFile(new or old or "", before, after))
        found = await asyncio.to_thread(planned_changes, files)
        facts = [
            self._say(
                f"planned.{short_id(one.path + chr(0) + one.name)}", _SEEN if one.seen else _UNSEEN,
                self._quote(QuoteKind.ITEM, one.name), self._quote(QuoteKind.FILE, one.path),
            )
            for one in found[:MAX_PLANNED]
        ]  # fmt: skip
        left = len(found) - MAX_PLANNED
        facts += self._more(
            "planned", left, "planned mark that came or went", "planned marks that came or went"
        )
        if unread:
            kinds = _kinds(kind_of(new or old or "") for new, old in unread)
            says = (
                f"Whether {'more ' if facts else ''}marks of planned items came or went is not known: "
                f"{len(unread)} of {many(len(pairs), 'changed file')} that can show words were not read "
                f"({kinds}), and will not be looked at again."
            )
            facts.append(self._say("planned", says, reason=SheetReason.TOO_MANY))
        return _Told(facts)


_SEEN = "Our rules now see the planned mark on this item in this file, and did not see it before."
_UNSEEN = (
    "Our rules no longer see the planned mark on this item in this file; whether it is live is not known."
)


def _kinds(kinds: Iterable[FileKind | None]) -> str:
    """How many files of each kind, in words."""
    counted = Counter(_KIND_WORDS[kind] if kind else "other code file" for kind in kinds)
    return ", ".join(f"{n} {words if n == 1 else _several(words)}" for words, n in counted.items())


def _several(words: str) -> str:
    return words.replace("file", "files", 1) if "file" in words else f"{words}s"


def _touched(shown_by: str, touched: frozenset[str]) -> bool:
    """Whether the file (or, with a ``/`` at the end, anything in the folder) that shows a service changed."""
    if shown_by.endswith("/"):
        return any(path.startswith(shown_by) for path in touched)
    return shown_by in touched


__all__ = ["TOO_SLOW", "Comparison"]
