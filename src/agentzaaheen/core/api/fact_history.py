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
    """The main branch's own commits as pull requests, commits without one, and how many not asked.

    Only the branch's own line is followed (each commit's first parent): the commits a merge brought in
    belong to its pull request.
    """
    by_commit = {pull.commit: pull for pull in merged if pull.commit is not None}
    listed = {commit.commit: commit for commit in history.commits}
    pulls: dict[int, MergedPull] = {}
    direct: list[RepoCommit] = []
    asked = unasked = 0
    at = listed.pop(tip.commit, None)
    while at is not None:
        pull = by_commit.get(at.commit)
        if pull is None and asked >= MAX_LOOKUPS:
            unasked += 1
        else:
            if pull is None:
                asked += 1
                pull = await source.pull_of(at.commit, tip.branch)
            if pull is None:
                direct.append(at)
            else:
                pulls[pull.number] = pull
        at = listed.pop(at.parents[0], None) if at.parents else None
    return list(pulls.values()), direct, unasked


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
