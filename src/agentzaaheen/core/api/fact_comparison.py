"""Two commits of a project's main branch compared, part by part, as facts (31 Dec 2026).

The parts are commits with their pull requests, product documents and pages, the outside services the
code uses, and items a page marks as planned. Each is read on its own: one that fails is "not known",
with why, and the others still count. Every list is cut and what was cut is counted. A renamed file is
one fact, not a removed and an added one; a rewritten history is said. Titles, first lines of commit
messages, paths and the names of planned items are people's words: they are only ever quotes.

:mod:`~agentzaaheen.core.api.fact_changes` decides whether there is anything to compare.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from agentzaaheen.core.api.fact_checkpoint import (
    PASSING,
    RULES,
    SOURCE,
    Changes,
    Checkpoint,
    HoldsCustomer,
    change_fact,
    checkpoint_of,
    tracked,
)
from agentzaaheen.core.api.facts import time_text
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, explain
from agentzaaheen.core.sdk.fact_sheet import Fact, Quote, QuoteKind, SheetReason, quote_of
from agentzaaheen.core.sdk.repo_changes import (
    ChangeSource,
    FileKind,
    MergedPull,
    RepoCommit,
    RepoHistory,
    RepoTip,
    file_fact_id,
    kind_of,
    short_id,
)
from agentzaaheen.core.sdk.repo_profile import PROVIDERS
from agentzaaheen.core.sdk.site_words import planned_names, site_words

MAX_PULLS = 20
MAX_COMMITS = 10
MAX_FILES = 25
MAX_PLANNED = 12
MAX_LOOKUPS = 15  # commits asked one by one whether a pull request brought them
MAX_PAGES_READ = 12  # changed pages whose words are compared, before and after
_KIND_WORDS: Mapping[FileKind, str] = {"document": "product document", "page": "page of the site or app"}


def _many(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else many or one + 's'}"


@dataclass(frozen=True)
class _Moves:
    """How the documents and pages differ; ``renamed``: new path to old path."""

    added: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    renamed: tuple[tuple[str, str], ...] = ()


class Comparison:
    """One comparison of two commits, part by part."""

    def __init__(  # noqa: PLR0913, PLR0917  # as what_changed
        self,
        source: ChangeSource,
        base: Checkpoint,
        tip: RepoTip,
        now: datetime,
        holds_customer: HoldsCustomer,
        wanted: Sequence[str],
    ) -> None:
        self._source = source
        self._base = base
        self._tip = tip
        self._now = now
        self._holds_customer = holds_customer
        self._wanted = tuple(wanted)
        self._since = time_text(base.checked_at)
        self._again = False  # a part failed in a way that may pass: no new checkpoint
        self._history: RepoHistory | None = None
        self._moves: _Moves | None = None
        self._files: dict[str, str] | None = None
        self._services: tuple[str, ...] | None = None
        self._base_gone = False

    async def run(self) -> Changes:
        """Every part, then the checkpoint if none of them has to be looked at again."""
        parts: tuple[tuple[str, str, Callable[[], Awaitable[list[Fact]]]], ...] = (
            ("main", "Which commits and pull requests reached the main branch", self._commits),
            ("files", "Whether documents or pages changed", self._documents),
            ("services", "Whether the code uses other services now", self._providers),
            ("planned", "Whether planned items on the pages went live, or back", self._planned),
        )
        facts: list[Fact] = []
        if self._tip.branch != self._base.branch:
            quote = self._quote(QuoteKind.DETAIL, self._tip.branch)
            facts.append(self._say("branch", "Another branch is the main branch now.", quote, weight=0))
        for name, what, read in parts:
            try:
                facts += await read()
            except SourceError as exc:
                self._again = self._again or exc.code in PASSING
                said = explain(exc.reason_code, vendor=SOURCE).what
                says = f"{what} since {self._since} is not known. {said}"
                facts.append(self._say(name, says, weight=0, reason=exc.reason_code))
        kept = None
        if not self._again:
            kept = checkpoint_of(self._base.repo, self._tip, self._now, self._files, self._services)
        return Changes(tuple(facts), kept)

    def _say(self, name: str, says: str, *quotes: Quote, weight: int = 1, reason: str | None = None) -> Fact:
        return change_fact(name, says, self._now, *quotes, weight=weight, reason=reason)

    def _quote(self, kind: QuoteKind, text: str) -> Quote:
        return quote_of(kind, text, self._holds_customer)

    # ---- commits and pull requests

    async def _commits(self) -> list[Fact]:
        merged = await self._source.merged(self._tip.branch)
        late = [p for p in merged if p.merged_at > self._base.checked_at]  # when the commits cannot tell
        try:
            self._history = await self._source.history(self._base.commit, self._tip.commit)
        except SourceError as exc:
            if exc.code is not SourceErrorCode.TOO_MUCH_DATA:
                raise
            return self._without_history(late, SheetReason.TOO_MANY, "there is too much to compare at once")
        if self._history is None:
            self._base_gone = True
            why = f"commit {self._base.commit[:7]}, the last one checked, is no longer in the repository"
            return self._without_history(late, SheetReason.HISTORY_GONE, why)
        history = self._history
        pulls, direct, unasked = await self._sorted_out(history, merged)
        listed = len(history.commits)
        if listed < history.total:  # the oldest were not looked at: pull requests by their time
            known = {p.number for p in pulls}
            pulls += [p for p in late if p.number not in known]
        words = (
            f"{_many(history.total, 'commit')} reached the main branch since {self._since}: "
            f"{_many(len(pulls), 'merged pull request')}, {_many(len(direct), 'commit')} without one"
        )
        left = history.total - listed
        words += f"; {_many(unasked, 'commit')} not looked up" if unasked else ""
        words += f"; {_many(left, 'commit')} too many to look at" if left else ""
        facts = [self._say("main", f"{words}.", weight=0)]
        if history.moved == "rewritten":
            says = (
                f"The main branch's history was rewritten since {self._since}: work from before may be gone "
                "from it, and work listed as new may be older."
            )
            facts.append(self._say("rewritten", says, weight=0))
        return [*facts, *self._pulls(pulls), *self._direct(direct)]

    def _without_history(self, late: Sequence[MergedPull], reason: SheetReason, why: str) -> list[Fact]:
        says = (
            f"Not every commit since {self._since} can be listed: {why}. Pull requests merged since then: "
            f"{len(late)} found among the newest."
        )
        return [self._say("main", says, weight=0, reason=reason), *self._pulls(late)]

    async def _sorted_out(
        self, history: RepoHistory, merged: Sequence[MergedPull]
    ) -> tuple[list[MergedPull], list[RepoCommit], int]:
        """The main branch's own commits as pull requests, commits without one, and how many not asked.

        Only the branch's own line is followed (each commit's first parent): the commits a merge brought
        in belong to its pull request.
        """
        by_commit = {pull.commit: pull for pull in merged if pull.commit is not None}
        listed = {commit.commit: commit for commit in history.commits}
        pulls: dict[int, MergedPull] = {}
        direct: list[RepoCommit] = []
        asked = unasked = 0
        at = listed.pop(self._tip.commit, None)
        while at is not None:
            pull = by_commit.get(at.commit)
            if pull is None and asked >= MAX_LOOKUPS:
                unasked += 1
            else:
                if pull is None:
                    asked += 1
                    pull = await self._source.pull_of(at.commit)
                if pull is None:
                    direct.append(at)
                else:
                    pulls[pull.number] = pull
            at = listed.pop(at.parents[0], None) if at.parents else None
        return list(pulls.values()), direct, unasked

    def _pulls(self, pulls: Sequence[MergedPull]) -> list[Fact]:
        newest = sorted(pulls, key=lambda p: (p.merged_at, p.number), reverse=True)
        facts = [
            self._say(
                f"pull.{pull.number}",
                f"Pull request #{pull.number} was merged on {pull.merged_at.date().isoformat()}.",
                self._quote(QuoteKind.TITLE, pull.title),
            )
            for pull in newest[:MAX_PULLS]
        ]
        return [*facts, *self._more("pulls", len(newest) - MAX_PULLS, "merged pull request")]

    def _direct(self, commits: Sequence[RepoCommit]) -> list[Fact]:
        facts = [
            self._say(
                f"commit.{commit.commit[:12]}",
                f"Commit {commit.commit[:7]} of {commit.at.date().isoformat()} is on the main branch without "
                "a pull request.",
                self._quote(QuoteKind.TITLE, commit.title),
                weight=2,
            )
            for commit in commits[:MAX_COMMITS]
        ]
        return [*facts, *self._more("commits", len(commits) - MAX_COMMITS, "commit without a pull request",
                                    "commits without a pull request")]  # fmt: skip

    def _more(self, name: str, left: int, one: str, many: str | None = None) -> list[Fact]:
        """What a cut list left out, counted; nothing when it was not cut."""
        if left <= 0:
            return []
        return [
            self._say(f"more.{name}", f"{_many(left, 'more ' + one, many and 'more ' + many)} not listed.")
        ]

    # ---- product documents and pages

    async def _documents(self) -> list[Fact]:
        after = await self._source.files(self._tip.commit)
        if after is None:
            raise SourceError(SourceErrorCode.UNAVAILABLE, "the newest commit is not there yet")
        self._files = tracked(after, self._wanted)
        before = await self._source.files(self._base.commit)
        if before is not None:
            old, new = tracked(before, self._wanted), self._files
        elif self._base.files is not None:  # the commit is gone: what was kept of it, by our own rules only
            self._base_gone = True
            old, new = tracked(self._base.files, ()), tracked(after, ())
        else:
            self._base_gone = True
            says = f"Which documents or pages changed since {self._since} is not known: none are kept."
            return [self._say("files", says, weight=0, reason=SheetReason.HISTORY_GONE)]
        moves = self._moves = _moves(old, new, self._history.renames if self._history is not None else {})
        return self._file_facts(moves)

    def _file_facts(self, moves: _Moves) -> list[Fact]:
        found: list[tuple[str, str, str, tuple[Quote, ...]]] = []  # by its earlier name, its name now, ...
        for new, old in moves.renamed:
            quotes = (self._quote(QuoteKind.FILE, new), self._quote(QuoteKind.OLD_FILE, old))
            found.append((old, new, "was renamed or moved", quotes))
        for paths, words in (
            (moves.added, "was added"),
            (moves.removed, "is no longer in the repository"),
            (moves.changed, "was changed"),
        ):
            found += [(path, path, words, (self._quote(QuoteKind.FILE, path),)) for path in paths]
        if not found:
            says = f"No product document or page was added, changed or removed since {self._since}."
            return [self._say("files", says, weight=2)]
        facts = [
            self._say(
                file_fact_id(before).removeprefix("changes."), f"A {self._kind(path)} {words}.", *quotes
            )
            for before, path, words, quotes in found[:MAX_FILES]
        ]
        return [*facts, *self._more("files", len(found) - MAX_FILES, "changed document or page",
                                    "changed documents or pages")]  # fmt: skip

    def _kind(self, path: str) -> str:
        kind = kind_of(path, self._wanted)
        return "document" if kind is None else _KIND_WORDS[kind]

    # ---- outside services the code uses

    async def _providers(self) -> list[Fact]:
        found = await self._source.services(self._tip, self._now)
        self._services = tuple(p.id for p in found)
        if self._base.services is None or self._base.rules != RULES:
            says = (
                "Whether the code uses other services now is not known: nothing earlier was found by the "
                "same rules, to compare with."
            )
            return [self._say("services", says, reason=SheetReason.RULES_CHANGED)]
        names = {rule.id: rule.name for rule in PROVIDERS}
        before, after = set(self._base.services), set(self._services)
        facts = [
            self._say(f"service.{one}", f"The code now uses {names[one]}; before it did not, by our rules.")
            for one in names
            if one in after - before
        ]
        facts += [
            self._say(
                f"service.{one}", f"Our rules no longer find {names[one]} in the code; they did before."
            )
            for one in names
            if one in before - after
        ]
        same = f"The code uses the same outside services as at {self._since}, by our rules."
        return facts or [self._say("services", same, weight=2)]

    # ---- planned items on the pages

    async def _planned(self) -> list[Fact]:
        """Items a page marks as planned ("Soon"), before and after, on the pages that changed."""
        if self._moves is None or self._base_gone:
            says = "Whether planned items went live, or back, is not known: the pages were not compared."
            reason = SheetReason.HISTORY_GONE if self._base_gone else SheetReason.PARTLY_READ
            return [self._say("planned", says, reason=reason)]
        pairs: list[tuple[str, str | None]] = [(new, old) for new, old in self._moves.renamed]
        pairs += [(path, path) for path in self._moves.changed]
        pairs += [(path, None) for path in self._moves.added]
        pages = [(new, old) for new, old in pairs if kind_of(new) == "page"]
        facts: list[Fact] = []
        for new, old in pages[:MAX_PAGES_READ]:
            after = await self._source.text(new, self._tip.commit) or ""
            before = "" if old is None else await self._source.text(old, self._base.commit) or ""
            facts += self._items(new, before, after)
        if len(pages) > MAX_PAGES_READ:
            says = (
                f"{_many(len(pages) - MAX_PAGES_READ, 'more changed page')} not looked at for planned items."
            )
            facts.append(self._say("more.pages", says, reason=SheetReason.TOO_MANY))
        elif not facts:
            facts.append(self._say("planned", "No planned item on a page went live, or back.", weight=2))
        left = len(facts) - MAX_PLANNED
        more = self._more("planned", left, "change of planned items", "changes of planned items")
        return [*facts[:MAX_PLANNED], *more]

    def _items(self, path: str, before: str, after: str) -> Iterable[Fact]:
        was, is_now = planned_names(site_words(before)), planned_names(site_words(after))
        for name in was:
            if name in is_now:
                continue
            words = (
                "is still on its page and no longer marked as planned"
                if name in after
                else "is no longer on its page"
            )
            yield self._item(path, name, f"An item that was marked as planned {words}.")
        for name in is_now:
            if name in was:
                continue
            words = "was on its page before without that mark" if name in before else "is new on its page"
            yield self._item(path, name, f"An item is now marked as planned (not there yet): it {words}.")

    def _item(self, path: str, name: str, says: str) -> Fact:
        quotes = (self._quote(QuoteKind.ITEM, name), self._quote(QuoteKind.FILE, path))
        return self._say(f"planned.{short_id(path + chr(0) + name)}", says, *quotes)


def _moves(old: Mapping[str, str], new: Mapping[str, str], renames: Mapping[str, str]) -> _Moves:
    """How two sets of files differ. A rename: the host said so, or one content under one new path."""
    added, removed = set(new) - set(old), set(old) - set(new)
    pairs = {to: was for to, was in renames.items() if to in added and was in removed}
    left_by_blob: dict[str, list[str]] = {}
    for path in sorted(removed - set(pairs.values())):
        left_by_blob.setdefault(old[path], []).append(path)
    for path in sorted(added - set(pairs)):
        same = left_by_blob.get(new[path], [])
        if same:
            pairs[path] = same.pop(0)
    return _Moves(
        added=tuple(sorted(added - set(pairs))),
        changed=tuple(sorted(p for p in set(old) & set(new) if old[p] != new[p])),
        removed=tuple(sorted(removed - set(pairs.values()))),
        renamed=tuple(sorted(pairs.items())),
    )


__all__ = ["Comparison"]
