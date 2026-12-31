"""The newest read of one source for one project, kept so code can judge it later (cards, agents, alerts).

A card is words and numbers for a screen; an agent's tool or a watch needs the read itself: what it said,
when, and whether the tries since have failed. Only health reads are kept this way (addresses, scheduled
jobs, a backend): never revenue, email or anything about a customer.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from agentzaaheen.core.sdk import BackendHealth, BackendState, HeartbeatReport, UptimeReport

type HealthRead = UptimeReport | HeartbeatReport | BackendHealth


@dataclass(frozen=True)
class HeldRead:
    """One source's newest good read (``None`` before the first) and the failures in a row since."""

    schedule: timedelta  # how often it is read: what "stale" is judged by
    read: HealthRead | None = None
    state: BackendState | None = None  # a backend's state alone, when read since ``read``
    state_newest: bool = False  # whether ``state`` was read after the newest failure too
    failures: int = 0  # tries in a row that failed since ``read``
    failing_since: datetime | None = None  # the first of them
    code: str = ""  # the newest failure's reason code

    def good(self, read: HealthRead) -> HeldRead:
        """After a good read: it is the newest, and nothing is failing."""
        return HeldRead(self.schedule, read)

    def saw(self, state: BackendState) -> HeldRead:
        """After a read of a backend's state alone. It says nothing of the rest, so failures stay counted."""
        return replace(self, state=state, state_newest=True)

    @property
    def backend(self) -> BackendHealth | None:
        """The backend as its newest reads show it.

        A newer state that says something else than the full read did stands alone: that read's services,
        disk and traffic belong to another state and an earlier time, so they are never shown beside it as
        if they were as new. The next full read brings them back.
        """
        full = self.read if isinstance(self.read, BackendHealth) else None
        if full is None or self.state is None or self.state.state is full.state:
            return full
        return BackendHealth(
            source=full.source,
            project_ref=full.project_ref,
            state=self.state.state,
            services=(),
            fetched_at=self.state.fetched_at,
        )

    def failed(self, code: str, at: datetime) -> HeldRead:
        """After a try that failed: the last good read is kept, with its own time."""
        return replace(
            self,
            state_newest=False,
            failures=self.failures + 1,
            failing_since=self.failing_since or at,
            code=code,
        )
