"""The newest read of one source for one project, kept so code can judge it later (cards, agents, alerts).

A card is words and numbers for a screen; an agent's tool or a watch needs the read itself: what it said,
when, and whether the tries since have failed. Only health reads are kept this way (addresses, scheduled
jobs, a backend): never revenue, email or anything about a customer.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from agentzaaheen.core.sdk import BackendHealth, BackendState, HeartbeatReport, ProjectState, UptimeReport

type HealthRead = UptimeReport | HeartbeatReport | BackendHealth


@dataclass(frozen=True)
class HeldRead:
    """One source's newest good read (``None`` before the first) and the failures in a row since."""

    schedule: timedelta  # how often it is read: what "stale" is judged by
    read: HealthRead | None = None
    state: BackendState | None = None  # a backend's state alone, when read since ``read``
    failures: int = 0  # tries in a row that failed since ``read``
    failing_since: datetime | None = None  # the first of them
    code: str = ""  # the newest failure's reason code

    def good(self, read: HealthRead) -> HeldRead:
        """After a good read: it is the newest, and nothing is failing."""
        return HeldRead(self.schedule, read)

    def saw(self, state: BackendState) -> HeldRead:
        """After a read of a backend's state alone. It says nothing of the rest, so failures stay counted."""
        return replace(self, state=state)

    @property
    def backend(self) -> BackendHealth | None:
        """The backend as its newest reads together show it: a newer state wins over the full read's."""
        full = self.read if isinstance(self.read, BackendHealth) else None
        if full is None or self.state is None or self.state.state is full.state:
            return full
        changed = {"state": self.state.state, "fetched_at": self.state.fetched_at}
        if self.state.state is ProjectState.PAUSED:  # a paused backend has no services or disk to speak of
            changed |= {"services": (), "disk_used_bytes": None, "disk_size_bytes": None}
        return full.model_copy(update=changed)

    def failed(self, code: str, at: datetime) -> HeldRead:
        """After a try that failed: the last good read is kept, with its own time."""
        return replace(self, failures=self.failures + 1, failing_since=self.failing_since or at, code=code)
