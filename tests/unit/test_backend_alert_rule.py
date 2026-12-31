"""The rule for a backend's phone alerts, tried on any order of events (31 Dec 2026).

**A trouble that lasts reaches the phone, whatever came before.** For any sequence of states, failed reads,
failed sends, restarts and clock changes: once the backend stays in one trouble and sends work again, exactly
that trouble has been told within :data:`LONGEST`, by a message sent after the last time it was fine; and
the last message sent always matches how the backend stands. Coming and going never floods the phone.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from hypothesis import example, given, settings
from hypothesis import strategies as st
from pydantic import SecretStr

from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.notify import BackendNews
from agentzaaheen.core.sdk import BackendHealth, BackendState, ProjectState
from agentzaaheen.core.sdk.backend_watch import BackendVendor, Stand
from agentzaaheen.core.store import WorkspaceRow
from tools.dashboard_backends import GAPS, QUIET, LaptopBackends, _read_kept, _write_kept

START = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
VENDOR = BackendVendor("otherbase", "Otherbase", "press Start in its console")
# The longest a lasting trouble may wait: the quiet time, or the last gap between two tries, and the reads
# that confirm it.
LONGEST = max(QUIET, GAPS[-1]) + 5 * MINUTE
UNREAD = "unread"
STANDS = {
    ProjectState.HEALTHY: Stand.FINE,
    ProjectState.PAUSED: Stand.PAUSED,
    ProjectState.UNHEALTHY: Stand.UNHEALTHY,
    ProjectState.FAILED: Stand.FAILED,
    ProjectState.REMOVED: Stand.REMOVED,
    ProjectState.UNKNOWN: Stand.UNKNOWN,
}
Now = ProjectState | str


@dataclass
class World:
    """One backend, minute by minute: real time only goes forward, the clock on the wall may not."""

    real: timedelta = timedelta(0)
    skew: timedelta = timedelta(0)
    state: Now = ProjectState.HEALTHY
    phone: bool = True
    held: HeldRead = field(default_factory=lambda: HeldRead(5 * MINUTE))
    sent: list[tuple[timedelta, Stand]] = field(default_factory=list)
    fine_run: int = 0  # reads in a row that said it is fine
    stamped: datetime | None = None  # the newest read's time, by the clock on the wall
    last_fine: timedelta | None = None  # when it was last known to be fine: two reads in a row

    def __post_init__(self) -> None:
        self.watch = self._start()

    def wall(self) -> datetime:
        return START + self.real + self.skew

    def _start(self) -> LaptopBackends:
        watch = LaptopBackends(
            held=(lambda _project, _vendor: self.held,),
            directory=WorkspaceDirectory((WorkspaceRow(UUID(int=1), "acme", "Acme"),)),
            clock=self.wall,
            vendors=(VENDOR,),
            topic=SecretStr("a-made-up-topic-0001"),
        )

        async def send(news: Sequence[BackendNews]) -> str | None:
            if not self.phone:
                return "net.unavailable"
            self.sent.append((self.real, news[0].change.stand))
            return None

        watch._send = send  # type: ignore[method-assign]
        return watch

    def restart(self) -> None:
        """What was only in memory is gone; what is written to the file is read back."""
        kept = {token: _write_kept(k) for token, k in self.watch._kept.items()}
        self.watch = self._start()
        self.watch._kept = {token: _read_kept(k) for token, k in kept.items()}

    async def minute(self) -> None:
        self.real += MINUTE
        now = self.wall()
        if isinstance(self.state, ProjectState):
            health = BackendHealth(
                source="otherbase", project_ref="refrefref", state=self.state, services=(), fetched_at=now
            )
            full = self.held.read is None or self.held.failures or self.real % (5 * MINUTE) == timedelta(0)
            seen = BackendState(state=self.state, fetched_at=now)
            self.held = self.held.good(health) if full else self.held.saw(seen)
            # Known to be fine: said so by its state, and by the last full read too.
            known = self.state is ProjectState.HEALTHY and self.held.backend == self.held.read
            # A read stamped no later than the one before (the clock was set back) starts the count again.
            counted = self.fine_run if self.stamped is not None and now > self.stamped else 0
            self.fine_run = counted + 1 if known else 0
        else:
            self.held = self.held.failed("source.unavailable", now)
            self.fine_run = 0
        self.stamped = now
        if self.fine_run >= 2:
            self.last_fine = self.real
        await self.watch.round()


FINE, PAUSED = ProjectState.HEALTHY, ProjectState.PAUSED
TROUBLES = [s for s in STANDS if s is not FINE]
# Mostly the two that matter most, so that one trouble comes back often enough to meet every rule about it.
STATE = st.one_of(st.sampled_from([FINE, PAUSED]), st.sampled_from([*STANDS, UNREAD]))
EVENT = st.one_of(
    st.tuples(st.just("state"), STATE, st.sampled_from([1, 2, 3, 6, 20, 40, 59, 61, 130])),
    st.tuples(st.just("state"), STATE, st.sampled_from([2, 3, 6, 40, 61])),
    st.tuples(st.just("phone"), st.booleans(), st.sampled_from([0, 1, 5, 70])),
    st.tuples(st.just("restart"), st.none(), st.just(1)),
    st.tuples(st.just("clock"), st.integers(-600, 600), st.sampled_from([1, 2, 30])),
    st.tuples(st.just("clock"), st.sampled_from([-3000, 3000]), st.just(1)),
)


async def live(world: World, events: Sequence[tuple[str, object, int]]) -> None:
    for what, how, minutes in events:
        if what == "state":
            world.state = how  # type: ignore[assignment]
        elif what == "phone":
            world.phone = bool(how)
        elif what == "restart":
            world.restart()
        else:
            world.skew += int(str(how)) * MINUTE
        for _ in range(minutes):
            await world.minute()


async def settle(world: World, state: Now) -> None:
    """The backend stays as it is now, and sends work again."""
    world.state, world.phone = state, True
    for _ in range(int(LONGEST / MINUTE)):
        await world.minute()


@settings(max_examples=300)
@example(  # paused, fine, paused again; fine for 40 minutes, too short to be told; then paused for good
    [
        ("state", FINE, 2),
        ("state", PAUSED, 3),
        ("state", FINE, 15),
        ("state", PAUSED, 70),
        ("state", FINE, 40),
    ],
    PAUSED,
)
@example(  # ... and the app was started again before it was paused again
    [
        ("state", FINE, 2),
        ("state", PAUSED, 3),
        ("phone", False, 0),
        ("state", FINE, 10),
        ("restart", None, 1),
    ],
    PAUSED,
)
@example(  # the phone could not be told that it was fine again
    [("state", FINE, 2), ("state", PAUSED, 3), ("phone", False, 0), ("state", FINE, 10)], PAUSED
)
@given(st.lists(EVENT, max_size=16), st.sampled_from(TROUBLES))
def test_a_trouble_that_lasts_reaches_the_phone_whatever_came_before(
    events: list[tuple[str, object, int]], trouble: ProjectState
) -> None:
    world = World()
    asyncio.run(live(world, events))
    asyncio.run(settle(world, trouble))
    assert world.sent
    told_at, told = world.sent[-1]
    assert told is STANDS[trouble]  # exactly this one, and it is the last thing said
    assert world.last_fine is None or told_at > world.last_fine  # said since it was last fine


@settings(max_examples=300)
@example([("state", FINE, 1), ("state", ProjectState.UNHEALTHY, 1)])  # seen once, then never read again
@given(st.lists(EVENT, max_size=16))
def test_the_last_message_matches_how_it_stands_when_it_is_fine_or_cannot_be_read(
    events: list[tuple[str, object, int]],
) -> None:
    world = World()
    asyncio.run(live(world, events))
    before = world.last_fine
    asyncio.run(settle(world, UNREAD))
    assert world.sent
    told_at, told = world.sent[-1]
    assert told is not Stand.FINE  # not read, or a trouble that was known before the reads failed
    assert before is None or told_at >= before
    asyncio.run(settle(world, ProjectState.HEALTHY))
    assert world.sent[-1][1] is Stand.FINE


@given(
    st.lists(
        st.tuples(st.sampled_from(TROUBLES), st.integers(2, 25)),
        min_size=20,
        max_size=40,
    )
)
def test_coming_and_going_never_floods_the_phone(spells: list[tuple[ProjectState, int]]) -> None:
    world = World()

    async def go() -> None:
        for trouble, minutes in spells:
            await live(world, [("state", trouble, minutes), ("state", ProjectState.HEALTHY, minutes)])

    asyncio.run(go())
    hours = world.real / timedelta(hours=1)
    assert len(world.sent) <= 2 + hours + 1  # two at once, then never more than one in an hour
