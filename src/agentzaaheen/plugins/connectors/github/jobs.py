"""Which "failed" runs never really ran: GitHub found no machine for one of their jobs.

GitHub then calls the whole run a failure, though no check failed. Everything
that says how a build or a pull request's checks ended asks here first, so the
answer is the same for every repository and on every page.
"""

from __future__ import annotations

from collections.abc import Iterable

from agentzaaheen.core.sdk import JsonGetter, SourceError
from agentzaaheen.plugins.connectors.github import mapping
from agentzaaheen.plugins.connectors.github.mapping import Json

JOBS_PER_PAGE = "100"
# Failed runs whose jobs are looked at in one read; any beyond these simply count as failed.
MAX_FAILED_LOOKS = 5


async def unstarted(http: JsonGetter, repo: str, runs: Iterable[Json]) -> set[int]:
    """The ids of the failed ``runs`` whose checks never got a machine. Jobs we cannot read stay failed."""
    failed = [mapping.count(run, "id") for run in runs if run.get("conclusion") == "failure"]
    found: set[int] = set()
    for run_id in failed[:MAX_FAILED_LOOKS]:
        try:
            page = await http.get_json(
                f"/repos/{repo}/actions/runs/{run_id}/jobs", {"filter": "latest", "per_page": JOBS_PER_PAGE}
            )
            if mapping.never_started(page):
                found.add(run_id)
        except SourceError:
            continue
    return found
