"""The commits and pull requests that reached a project's main branch, as facts (31 Dec 2026).

Counts are only given bare ("0 commits without one") when every commit was looked at. Otherwise the words
say what was looked at, what was not looked up, and how many commits in between were left out.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

from agentzaaheen.core.api.fact_checkpoint import Mark, change_fact, many
from agentzaaheen.core.api.facts import time_text
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.sdk.fact_sheet import Fact, Quote, QuoteKind, SheetReason
from agentzaaheen.core.sdk.repo_changes import ChangeSource, MergedPull, RepoCommit, RepoHistory, RepoTip

MAX_PULLS = 20
MAX_COMMITS = 10
MAX_LOOKUPS = 15  # commits asked one by one whether a pull request brought them

Quoted = Callable[[QuoteKind, str], Quote]


async def commit_facts(
    source: ChangeSource, mark: Mark, tip: RepoTip, now: datetime, quote: Quoted
) -> tuple[list[Fact], Mapping[str, str]]:
    """What reached the main branch since ``mark``, and the renames the host told of on the way."""
    since = time_text(mark.checked_at)
    merged = await source.merged(tip.branch)
    late = [p for p in merged if p.merged_at > mark.checked_at]  # by time, when the commits cannot tell
    reason, why = (
        SheetReason.HISTORY_GONE,
        (f"commit {mark.commit[:7]}, the last one checked, is no longer in the repository"),
    )
    try:
        history = await source.history(mark.commit, tip.commit)
    except SourceError as exc:
        if exc.code is not SourceErrorCode.TOO_MUCH_DATA:
            raise
        history, reason, why = None, SheetReason.TOO_MANY, "there is too much to compare at once"
    if history is None:
        found = many(len(late), "one was found", "were found") if late else "none was found"
        says = (
            f"Not every commit since {since} can be listed: {why}. Pull requests merged since then: {found} "
            f"among the {len(merged)} looked at."
        )
        return [change_fact("main", says, now, weight=0, reason=reason), *_pulls(late, now, quote)], {}
    pulls, direct, unasked = await _sorted_out(source, tip, history, merged)
    left = history.total - len(history.commits)
    if left:  # some commits were not looked at: their pull requests by time
        known = {p.number for p in pulls}
        pulls += [p for p in late if p.number not in known]
    facts = [change_fact("main", _headline(history, since, pulls, direct, unasked, left), now, weight=0)]
    if history.moved == "rewritten":
        says = (
            f"The main branch's history was rewritten since {since}: work from before may be gone from it, "
            "and work listed as new may be older."
        )
        facts.append(change_fact("rewritten", says, now, weight=0))
    return [*facts, *_pulls(pulls, now, quote), *_direct(direct, now, quote)], history.renames


def _headline(  # noqa: PLR0913, PLR0917  # everything that was counted
    history: RepoHistory, since: str, pulls: Sequence[MergedPull], direct: Sequence[RepoCommit], unasked: int,
    left: int,
) -> str:  # fmt: skip
    came = f"{many(history.total, 'commit')} reached the main branch since {since}"
    if not unasked and not left:
        return (
            f"{came}: {many(len(pulls), 'merged pull request')}, {many(len(direct), 'commit')} without one."
        )
    parts = [f"at least {many(len(pulls), 'merged pull request')}"] if pulls else []
    parts += [f"at least {many(len(direct), 'commit')} without one"] if direct else []
    parts += [f"{many(unasked, 'commit')} not looked up"] if unasked else []
    parts += [f"{many(left, 'commit')} in between were not looked at"] if left else []
    return f"{came}: {'; '.join(parts)}."


async def _sorted_out(
    source: ChangeSource, tip: RepoTip, history: RepoHistory, merged: Sequence[MergedPull]
) -> tuple[list[MergedPull], list[RepoCommit], int]:
    """Every listed commit, as part of a pull request, as one without, or as not asked; how many of those.

    A merged pull request counts wherever its commit stands, also behind the second parent of a merge
    (someone pulled it into their own work and pushed both). The commits it brought in belong to it. What
    is left is asked about one by one, the newest first.
    """
    left = {commit.commit: commit for commit in history.commits}
    parents = {commit.commit: commit.parents for commit in history.commits}
    pulls: dict[int, MergedPull] = {}

    def count(pull: MergedPull) -> None:
        pulls[pull.number] = pull
        for commit in _brought(pull.commit, parents):
            left.pop(commit, None)

    for pull in merged:
        if pull.commit in parents:
            count(pull)
    direct: list[RepoCommit] = []
    asked = 0
    for commit in reversed(history.commits):
        if commit.commit not in left or asked >= MAX_LOOKUPS:
            continue
        asked += 1
        found = await source.pull_of(commit.commit, tip.branch)
        del left[commit.commit]
        if found is None:
            direct.append(commit)
        else:
            count(found)
    return list(pulls.values()), direct, len(left)


def _brought(commit: str | None, parents: Mapping[str, tuple[str, ...]]) -> set[str]:
    """The commit a pull request became and, for a merge, the ones only it brought in."""
    if commit is None or commit not in parents:
        return set()
    first, *others = parents[commit] or ("",)
    return {commit} | (_behind(others, parents) - _behind([first], parents))


def _behind(start: Sequence[str], parents: Mapping[str, tuple[str, ...]]) -> set[str]:
    """These commits and all before them, as far as they are listed."""
    found: set[str] = set()
    todo = list(start)
    while todo:
        at = todo.pop()
        if at in parents and at not in found:
            found.add(at)
            todo += parents[at]
    return found


def _pulls(pulls: Sequence[MergedPull], now: datetime, quote: Quoted) -> list[Fact]:
    newest = sorted(pulls, key=lambda p: (p.merged_at, p.number), reverse=True)
    facts = [
        change_fact(
            f"pull.{pull.number}",
            f"Pull request #{pull.number} was merged on {pull.merged_at.date().isoformat()}.",
            now,
            quote(QuoteKind.TITLE, pull.title),
        )
        for pull in newest[:MAX_PULLS]
    ]
    left = len(newest) - MAX_PULLS
    if left > 0:
        says = f"{many(left, 'more merged pull request')} not listed."
        facts.append(change_fact("more.pulls", says, now))
    return facts


def _direct(commits: Sequence[RepoCommit], now: datetime, quote: Quoted) -> list[Fact]:
    facts = [
        change_fact(
            f"commit.{commit.commit[:12]}",
            f"Commit {commit.commit[:7]} of {commit.at.date().isoformat()} is on the main branch without a "
            "pull request into it.",
            now,
            quote(QuoteKind.TITLE, commit.title),
            weight=2,
        )
        for commit in commits[:MAX_COMMITS]
    ]
    left = len(commits) - MAX_COMMITS
    if left > 0:
        words = many(left, "more commit without a pull request", "more commits without a pull request")
        facts.append(change_fact("more.commits", f"{words} not listed.", now))
    return facts


__all__ = ["MAX_LOOKUPS", "MAX_PULLS", "commit_facts"]
