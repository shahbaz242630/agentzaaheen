"""When a project's backend changed for the worse or the better, whoever hosts it (30 Dec 2026).

Pure rules over :class:`~agentzaaheen.core.sdk.BackendHealth`, with no vendor named: a vendor plugs in with a
connector that returns ``BackendHealth`` (the SDK's ``BackendSource``) and a :class:`BackendVendor`, its
name and how its owner starts a paused project again. The 5-minute Monitoring (a finding) and the phone
alert both ask :func:`advance`, so they can never disagree.

- **Paused, failed or removed** is the vendor's own plain answer: one good read is enough.
- **Unhealthy, a state we do not know, or healthy again after a trouble** must be read twice in a row: one
  read can catch a blip, and a backend that comes and goes must not be told each time.
- **Could not be read** needs two failed tries in a row, and is never said as paused or as fine. While a
  trouble already told lasts, it adds nothing.
- **Starting** (restoring, restarting) is neither: nothing is said until it settles.
- Each change is told once. A backend already in trouble at the first look is told once, then stays quiet:
  some owners pause a project on purpose.

:class:`Mark` is what is kept between looks, across a restart too: short codes and times only.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from agentzaaheen.core.sdk.backend import BackendHealth, BackendState, ProjectState

CONFIRM = 2  # failed tries in a row before "could not be read", as uptime confirms a failure
OLDEST = timedelta(minutes=15)  # a read older than this (or three missed reads, if longer) is no read
_VERSION = "1"
_NONE = "-"


@dataclass(frozen=True)
class BackendVendor:
    """One backend service, in our own words: its connector's id, its name and how its owner resumes it."""

    id: str
    name: str
    resume: str  # what the owner does, after "To start it again,"


class Stand(StrEnum):
    """How a backend stands, as far as its reads say."""

    FINE = "fine"
    PAUSED = "paused"
    UNHEALTHY = "unhealthy"
    FAILED = "failed"
    REMOVED = "removed"
    UNKNOWN = "unknown"  # the vendor names a state we do not know
    UNREAD = "unread"  # it could not be read


@dataclass(frozen=True)
class BackendLook:
    """One project's newest backend read as the app holds it, and the tries that failed since."""

    every: timedelta  # how often it is read
    health: BackendHealth | None = None
    state: BackendState | None = None  # its state alone, when read since ``health``
    state_newest: bool = False  # whether ``state`` was read after the newest failure too
    failures: int = 0
    failing_since: datetime | None = None
    code: str = ""  # the newest failure's reason code


@dataclass(frozen=True)
class Mark:
    """Where the last look left it: how it stood, the last read that was fine, the first that was not."""

    stand: Stand | None = None  # None: nothing was settled yet
    fine_at: datetime | None = None
    bad_at: datetime | None = None
    maybe: Stand | None = None  # seen once, waiting to be confirmed
    maybe_at: datetime | None = None

    def text(self) -> str:
        """The mark as one short line of codes (a bookmark's value)."""
        parts = (self.stand, self.fine_at, self.bad_at, self.maybe, self.maybe_at)
        return "|".join((_VERSION, *(_part(p) for p in parts)))

    @classmethod
    def read(cls, text: str | None) -> Mark:
        """A kept mark; one that no longer reads as one starts afresh (the trouble may be told once more)."""
        parts = (text or "").split("|")
        if len(parts) != 6 or parts[0] != _VERSION:
            return cls()
        try:
            return cls(_stand(parts[1]), _time(parts[2]), _time(parts[3]), _stand(parts[4]), _time(parts[5]))
        except ValueError:
            return cls()


@dataclass(frozen=True)
class BackendChange:
    """One change worth telling: how it stands now, how it stood, and what the reads show of when."""

    stand: Stand
    was: Stand | None  # None: nothing was known before this look
    fine_at: datetime | None  # the last read that was fine, if one is known
    bad_at: datetime | None  # the first read (or failed try) of the trouble
    at: datetime  # the read (or try) that said so
    services: tuple[str, ...] = ()  # the services that were unhealthy
    code: str = ""  # why it could not be read


@dataclass(frozen=True)
class _Seen:
    stand: Stand
    at: datetime
    again_after: timedelta | None = None  # None: enough on its own; else a later look must say it too


def advance(look: BackendLook, kept: Mark, now: datetime) -> tuple[Mark, BackendChange | None]:
    """The mark to keep after ``look``, and the change to tell (``None``: nothing new)."""
    seen = _seen(look, now)
    if seen is None:
        return kept, None
    settled = replace(kept, maybe=None, maybe_at=None)
    services = tuple(s.name for s in look.health.services if not s.healthy) if look.health else ()
    if seen.stand is Stand.FINE and kept.stand in {None, Stand.FINE}:
        return Mark(Stand.FINE, fine_at=seen.at), None
    if seen.stand is kept.stand or (seen.stand is Stand.UNREAD and kept.stand not in {None, Stand.FINE}):
        return settled, None
    first = kept.maybe_at if kept.maybe is seen.stand else None
    if first is not None and first > seen.at:
        first = None  # the clock was set back: that sighting has no place in time, so confirming starts again
    if seen.again_after is not None and (first is None or seen.at - first <= seen.again_after):
        return replace(kept, maybe=seen.stand, maybe_at=first or seen.at), None
    if seen.stand is Stand.FINE:
        change = BackendChange(Stand.FINE, kept.stand, kept.fine_at, kept.bad_at, first or seen.at)
        return Mark(Stand.FINE, fine_at=seen.at), change
    mark = Mark(seen.stand, fine_at=kept.fine_at, bad_at=first or _first_met(look, seen))
    change = BackendChange(
        seen.stand, kept.stand, mark.fine_at, mark.bad_at, seen.at,
        services=services if seen.stand is Stand.UNHEALTHY else (),
        code=look.code if seen.stand is Stand.UNREAD else "",
    )  # fmt: skip
    return mark, change


def _first_met(look: BackendLook, seen: _Seen) -> datetime:
    """When the trouble was first met: the first failed try in the row, else the read itself."""
    return look.failing_since or seen.at if seen.stand is Stand.UNREAD else seen.at


_SURE = {
    ProjectState.PAUSED: Stand.PAUSED,
    ProjectState.FAILED: Stand.FAILED,
    ProjectState.REMOVED: Stand.REMOVED,
}


def _trouble(state: ProjectState, at: datetime) -> _Seen | None:
    """What a state says by itself; ``None`` for healthy and for starting."""
    sure = _SURE.get(state)
    if sure is not None:
        return _Seen(sure, at)
    twice = {ProjectState.UNKNOWN: Stand.UNKNOWN, ProjectState.UNHEALTHY: Stand.UNHEALTHY}.get(state)
    return None if twice is None else _Seen(twice, at, again_after=timedelta(0))


def _seen(look: BackendLook, now: datetime) -> _Seen | None:  # noqa: PLR0911  # one return per answer
    """What the newest read says, or ``None`` when it settles nothing (one failed try, still starting)."""
    if look.state is not None:
        trouble = _trouble(look.state.state, look.state.fetched_at)
        # The state could be read, so it is known even when the rest cannot be. One that must be seen twice
        # counts only while it is still read: else it would hide for ever that nothing can be read.
        if trouble is not None and (trouble.again_after is None or look.state_newest):
            return trouble
    if look.failures >= CONFIRM:
        return _Seen(Stand.UNREAD, now)
    health = look.health
    if health is None:
        return None
    alive = look.state.fetched_at if look.state is not None and look.state_newest else health.fetched_at
    if now - alive > max(OLDEST, look.every * 3):
        # Nobody has read it, and no try failed either: a machine just woken reads again within ``every``.
        return _Seen(Stand.UNREAD, now, again_after=look.every * 2)
    if look.failures:
        return None
    if look.state is not None and look.state.state is not health.state:
        return None  # starting, or healthy again since the full read: the next full read says the rest
    trouble = _trouble(health.state, health.fetched_at)
    if trouble is not None or health.state is ProjectState.STARTING:
        return trouble
    if health.healthy_services < len(health.services):
        return _Seen(Stand.UNHEALTHY, health.fetched_at, again_after=timedelta(0))
    at = health.fetched_at if look.state is None else look.state.fetched_at
    return _Seen(Stand.FINE, at, again_after=timedelta(0))  # after a trouble only


def _part(value: Stand | datetime | None) -> str:
    if value is None:
        return _NONE
    return value.value if isinstance(value, Stand) else value.astimezone(UTC).isoformat()


def _stand(text: str) -> Stand | None:
    return None if text == _NONE else Stand(text)


def _time(text: str) -> datetime | None:
    if text == _NONE:
        return None
    found = datetime.fromisoformat(text)
    if found.tzinfo is None:
        raise ValueError("a kept time names its zone")
    return found
