"""GitHub JSON to the SDK's ``RepoHealth``: counts, one commit id and times, nothing written by people.

Only these fields are ever read: a repository's ``default_branch``, a search's
``total_count`` and ``incomplete_results``, and each workflow run's
``workflow_id``, ``head_sha``, ``status``, ``conclusion``, ``created_at`` and
``updated_at``, ``id``, ``event`` and ``head_repository.full_name``; and of a
failed run's jobs, ``conclusion``, ``runner_id`` and how many ``steps``. (A pull
request's own read, ``review.py``, also uses the title and names.) Titles,
bodies, people's names and commit messages are never touched.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from agentzaaheen.core.sdk import BuildState, SourceError, SourceErrorCode
from agentzaaheen.core.sdk.code_review import CheckResult

SOURCE = "github"

Json = Mapping[str, object]

# A workflow run that has not finished yet (GitHub's run ``status`` values).
_UNFINISHED = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
# How a finished run ended: these count as a broken build ...
_FAILING = frozenset({"failure", "timed_out", "startup_failure", "action_required"})
# ... only this one is a pass ...
_PASSING = "success"
# ... and these are neither: the run never reached a verdict on the code.
_NO_VERDICT = frozenset({"neutral", "skipped", "cancelled", "stale"})
# Runs on the main branch we trust: our own pushes, schedules and manual starts. A pull request
# from a fork can carry a branch also called "main", so its runs must never decide the build.
_OWN_EVENTS = frozenset({"push", "schedule", "workflow_dispatch"})
_BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,255}")
_SHA_LENGTH = 40
_HEX = frozenset("0123456789abcdef")


def _bad(what: str) -> SourceError:
    return SourceError(SourceErrorCode.BAD_RESPONSE, f"github sent an unusable {what}")


def obj(value: object, what: str) -> Json:
    """``value`` as a JSON object, or raise."""
    if not isinstance(value, Mapping):
        raise _bad(what)
    return value


def objects(value: object, what: str) -> list[Json]:
    """``value`` as a list of JSON objects, or raise."""
    if not isinstance(value, list):
        raise _bad(what)
    return [obj(item, what) for item in value]


def text(data: Json, key: str) -> str:
    """A required, non-empty string field."""
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise _bad(key)
    return value


def count(data: Json, key: str) -> int:
    """A required whole number, zero or more (``True`` is not a number here)."""
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise _bad(key)
    return value


def time(data: Json, key: str) -> datetime:
    """A required ISO 8601 time with a timezone."""
    try:
        value = datetime.fromisoformat(text(data, key))
    except ValueError:
        raise _bad(key) from None
    if value.tzinfo is None:
        raise _bad(key)
    return value


def commit(data: Json, key: str) -> str:
    """A full 40-character commit id."""
    value = text(data, key)
    if len(value) != _SHA_LENGTH or not set(value) <= _HEX:
        raise _bad(key)
    return value


def branch(data: Json, key: str) -> str:
    """A branch name made only of the characters git refs are written with here (no spaces or ``;``)."""
    value = text(data, key)
    if not _BRANCH.fullmatch(value):
        raise _bad(key)
    return value


def search_total(page: Json) -> int:
    """The match count of one search. A count GitHub says is incomplete is refused, not shown."""
    if page.get("incomplete_results") is not False:
        raise SourceError(SourceErrorCode.UNKNOWN_VALUE, "github could not finish counting")
    return count(page, "total_count")


@dataclass(frozen=True)
class Build:
    """The main branch's build, summed over its workflows (the result of :func:`build`)."""

    state: BuildState
    commit: str | None
    failing: int
    finished_at: datetime | None
    never_started: int = 0


def _order(run: Json) -> tuple[datetime, int]:
    """Newest first by start time, then by run id, so equal times always sort the same way."""
    return time(run, "created_at"), count(run, "id")


def _ours(run: Json, repo: str) -> bool:
    """Whether a run is our own push, schedule or manual start (never someone else's pull request)."""
    if text(run, "event") not in _OWN_EVENTS:
        return False
    source = text(obj(run.get("head_repository"), "head_repository"), "full_name")
    return source.lower() == repo.lower()


def newest_runs(runs: Iterable[Json], *, per_event: bool = False) -> list[Json]:
    """Each workflow's newest run; ``per_event``: of each event that started it (push, pull request)."""
    latest: dict[tuple[int, object], Json] = {}
    for run in runs:
        workflow = count(run, "workflow_id"), run.get("event") if per_event else None
        if workflow not in latest or _order(run) > _order(latest[workflow]):
            latest[workflow] = run
    return list(latest.values())


def result(run: Json) -> CheckResult:
    """How one run stands. A status or conclusion we do not know raises: it is never taken as a pass."""
    status = text(run, "status")
    if status in _UNFINISHED:
        return "running"
    if status != "completed":
        raise SourceError(SourceErrorCode.UNKNOWN_VALUE, "github sent a run status we do not know")
    conclusion = text(run, "conclusion")
    if conclusion == _PASSING:
        return "passed"
    if conclusion in _FAILING:
        return "failed"
    if conclusion == "cancelled":
        return "cancelled"
    if conclusion == "skipped":
        return "skipped"
    if conclusion in _NO_VERDICT:
        return "no_verdict"
    raise SourceError(SourceErrorCode.UNKNOWN_VALUE, "github sent a run conclusion we do not know")


def failed_runs(runs: Iterable[Json], repo: str) -> list[int]:
    """The ids of our newest runs GitHub calls a failure: their jobs say whether a check really failed."""
    latest = newest_runs(run for run in runs if _ours(run, repo))
    return [count(run, "id") for run in latest if run.get("conclusion") == "failure"]


def never_started(page: Json) -> bool:
    """Whether a "failed" run failed only because GitHub found no machine for some of its jobs.

    GitHub then marks the job cancelled, with no runner and no steps, and the run a failure. Every
    other job must have passed or been skipped, and every job must be on this page; any doubt is a no.
    """
    jobs = objects(page.get("jobs"), "jobs")
    if count(page, "total_count") != len(jobs):
        return False
    rest = [job for job in jobs if job.get("conclusion") not in {_PASSING, "skipped", "neutral"}]
    return bool(rest) and all(
        job.get("conclusion") == "cancelled" and job.get("runner_id") in {0, None} and job.get("steps") == []
        for job in rest
    )


def build(runs: Sequence[Json], repo: str, unstarted: Collection[int] = ()) -> Build:
    """How the main branch builds: each workflow's latest run of ours there decides.

    One failed workflow fails the build, even while others still run. Otherwise
    any unfinished workflow means it is still running. A pass needs at least one
    workflow that succeeded; all cancelled or skipped is "inconclusive", never a pass.
    ``unstarted`` are runs whose checks never got a machine (:func:`never_started`): not a
    failure, but not a pass either, so one of them leaves the build inconclusive.
    """
    latest = newest_runs(run for run in runs if _ours(run, repo))
    if not latest:
        return Build(BuildState.NONE, None, 0, None)
    head = commit(max(latest, key=_order), "head_sha")
    failing = 0
    waiting = 0
    running = False
    passed = False
    finished: list[datetime] = []
    for run in latest:
        ended = result(run)
        if ended == "running":
            running = True
            continue
        if ended == "failed" and count(run, "id") in unstarted:
            waiting += 1
        else:
            failing += ended == "failed"
        passed = passed or ended == "passed"
        finished.append(time(run, "updated_at"))
    if failing:
        return Build(BuildState.FAILED, head, failing, max(finished), waiting)
    if running:
        return Build(BuildState.RUNNING, head, 0, None, waiting)
    state = BuildState.PASSED if passed and not waiting else BuildState.INCONCLUSIVE
    return Build(state, head, 0, max(finished), waiting)
