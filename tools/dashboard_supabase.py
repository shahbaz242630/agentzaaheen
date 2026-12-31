"""Supabase on this laptop: each listed project read often, shown as Backend cards (F03 slice 6).

The list lives in ``projects/supabase.yaml`` (git-ignored and path-guarded,
Rulebook §7b). Each project names its Supabase project ref and the
environment variable that holds the scoped, read-only token for its
organization (one token per organization)::

    sandoq-kin: {ref: abcdefghijklmnopqrst, token_env: SUPABASE_READ_TOKEN_SANDOQ}
    zaaheen: {ref: ..., token_env: ..., unused: [rest]}   # a service switched off on purpose

Tokens come from environment variables only and are never printed. A project
whose token is missing or refused shows why on its card; the others still show.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from agentzaaheen.core.api import Portfolio
from agentzaaheen.core.api.backend import CARD_ID, backend_card, failed_backend_card
from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.api.overlay import CardMaker, OverlayPortfolio
from agentzaaheen.core.api.views import Card
from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.runner.connections import READ_LIMIT_S, SLOW_DOWN, STATE_EVERY, STATE_LIMIT_S
from agentzaaheen.core.sdk import (
    PROJECT_REF,
    BackendHealth,
    BackendState,
    SourceError,
    SourceErrorCode,
    explain,
    get_logger,
    say,
)
from agentzaaheen.plugins.connectors import supabase
from tools.dashboard_backends import HeldReads
from tools.dashboard_reread import Reread
from tools.dashboard_sources import ListNotUsableError

# Read in full at start and every 5 minutes, and only the state each minute in between: a project can pause by
# itself, and an hour was too slow to hear of it. A full read is about five requests, a state read one.
# Supabase allows 120 a minute for each user, project and endpoint (30 for the usage counts), so projects that
# share a token do not use up each other's allowance.
SUPABASE_SCHEDULE = timedelta(minutes=5)
TICK = STATE_EVERY
AT_ONCE = 4  # projects read beside each other, so one that is slow holds up few others
MAX_LIST_BYTES = 16 * 1024
SOURCE_LABEL = "Supabase (live)"

Clock = Callable[[], datetime]


class SupabaseListError(Exception):
    """The project list could not be used; the message says why in plain words."""


class SupabaseProject(BaseModel):
    """One project on the list: its Supabase ref and where its organization's token is."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str = Field(pattern=PROJECT_REF)
    token_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]{2,63}$")
    # Services the project switched off on purpose (e.g. Zaaheen's Data API, "rest"): never asked about.
    unused: tuple[Literal["db", "auth", "rest", "storage", "realtime"], ...] = ()


def load_supabase(path: Path, projects: Collection[str]) -> dict[str, SupabaseProject]:
    """Each project's Supabase ref and token variable from ``path``; only known projects are allowed."""
    try:
        raw = path.read_bytes()
    except OSError:
        raise SupabaseListError(f"the Supabase list {path} could not be read") from None
    if len(raw) > MAX_LIST_BYTES:
        raise SupabaseListError("the Supabase list is too big")
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError):
        raise SupabaseListError("the Supabase list is not valid YAML") from None
    if not isinstance(data, dict) or not data:
        raise SupabaseListError("the Supabase list must map each project to its ref and token variable")
    out: dict[str, SupabaseProject] = {}
    for project, entry in data.items():
        if project not in projects:
            raise SupabaseListError(f"the Supabase list names an unknown project: {project!r}")
        try:
            out[project] = SupabaseProject.model_validate(entry)
        except ValidationError as exc:
            raise SupabaseListError(f"{project}: not usable ({exc.errors()[0]['msg']})") from None
    return out


class SupabaseReads:
    """Reads each listed project: in full every 5 minutes, and only its state each minute in between.

    A project is read by one call at a time (:meth:`tick` ends before the next begins), the projects beside
    each other. After "too many requests" everything with that token waits, longer each time. A read that
    fails keeps the last good one; :attr:`held` knows how each stands.
    """

    def __init__(
        self,
        listed: Mapping[str, SupabaseProject],
        env: Mapping[str, str],
        *,
        clock: Clock,
        transport: httpx.AsyncBaseTransport | None = None,
        held: HeldReads | None = None,
    ) -> None:
        self._listed = dict(listed)
        self._env = env
        self._clock = clock
        self._transport = transport
        self.held = held if held is not None else HeldReads(supabase.SOURCE, SUPABASE_SCHEDULE)
        self._full_at: dict[str, datetime] = {}  # when each project's last full read was begun
        self._slowed: dict[str, tuple[int, datetime]] = {}  # by token: refusals in a row, and until when
        self._log = get_logger("agentzaaheen.supabase")

    async def tick(self) -> int:
        """Read what is due of every project; how many could not be read in full the last time."""
        now = self._clock()
        due = [p for p, entry in self._listed.items() if not self._waits(entry.token_env, now)]
        few = asyncio.Semaphore(AT_ONCE)

        async def one(project: str) -> None:
            async with few:
                await self._read(project, now)

        async with asyncio.TaskGroup() as group:
            for project in due:
                group.create_task(one(project))
        return sum(1 for project in self._listed if (h := self.of(project)) is not None and h.failures)

    def of(self, project: str) -> HeldRead | None:
        """How ``project`` stands (``None``: not listed, or not read yet)."""
        return self.held.of(project, supabase.SOURCE)

    def _waits(self, token_env: str, now: datetime) -> bool:
        _, until = self._slowed.get(token_env, (0, now))
        return now < until <= now + SLOW_DOWN[-1]  # further ahead than any pause: the clock was set back

    async def _read(self, project: str, now: datetime) -> None:
        last = self._full_at.get(project)
        # Due a little early, so ticks that run a few seconds late never stretch five minutes to six.
        if last is None or not timedelta(0) <= now - last < SUPABASE_SCHEDULE - TICK / 2:
            self._full_at[project] = now
            self.held.add({project: await self._full(project, now)}, now)
        else:
            state = await self._state(project, now)
            if state is not None:
                self.held.saw(project, state)

    async def _full(self, project: str, now: datetime) -> BackendHealth | str:
        """One full read: the project's health, or the reason code of its failure."""
        entry = self._listed[project]
        key = self._key(entry)
        if key is None:
            return SourceErrorCode.AUTH.value
        try:
            async with asyncio.timeout(READ_LIMIT_S), self._client(key) as http:
                health = await supabase.SupabaseSource(http, entry.ref, unused=entry.unused).fetch(now=now)
        except TimeoutError:
            return SourceErrorCode.UNAVAILABLE.value
        except SourceError as exc:
            self._paced(entry.token_env, exc)
            return exc.reason_code
        self._slowed.pop(entry.token_env, None)
        return health

    async def _state(self, project: str, now: datetime) -> BackendState | None:
        """Only the project's state; ``None`` when it could not be read: the full read judges that."""
        entry = self._listed[project]
        key = self._key(entry)
        if key is None:
            return None
        try:
            async with asyncio.timeout(STATE_LIMIT_S), self._client(key) as http:
                state = await supabase.SupabaseSource(http, entry.ref).state(now=now)
        except (SourceError, TimeoutError) as exc:
            self._paced(entry.token_env, exc)
            say(self._log, "connector_state_unread", source=supabase.SOURCE, project=project,
                kind=type(exc).__name__)  # fmt: skip
            return None
        self._slowed.pop(entry.token_env, None)
        return state

    def _paced(self, token_env: str, exc: Exception) -> None:
        """After "too many requests" nothing is asked with that token for a while, longer each time."""
        if not isinstance(exc, SourceError) or exc.code is not SourceErrorCode.RATE_LIMITED:
            return
        now = self._clock()
        times, until = self._slowed.get(token_env, (0, now))
        if times and now < until:
            return  # another project with this token was told the same in this tick
        gap = SLOW_DOWN[min(times, len(SLOW_DOWN) - 1)]
        self._slowed[token_env] = (times + 1, now + gap)
        projects = ", ".join(sorted(p for p, e in self._listed.items() if e.token_env == token_env))
        say(self._log, "connector_slowed", source=supabase.SOURCE, project=projects,
            delay_s=int(gap.total_seconds()))  # fmt: skip

    def _key(self, entry: SupabaseProject) -> str | None:
        raw = self._env.get(entry.token_env, "").strip()
        return raw if raw and raw.isascii() and raw.isprintable() and " " not in raw else None

    def _client(self, key: str) -> JsonClient:
        return JsonClient(
            supabase.BASE_URL,
            policy=NetPolicy(allowed_hosts=supabase.ALLOWED_HOSTS),
            headers=supabase.API_HEADERS,
            secret_headers={"Authorization": SecretStr(f"Bearer {key}")},
            transport=self._transport,
        )


def supabase_maker(held: Callable[[], HeldRead | None], clock: Clock) -> CardMaker:
    """Builds one project's Backend card, judging freshness each time it is shown.

    One read that failed keeps the last good one on show; once that is too old, the card says why.
    """

    def make() -> Card:
        now = held() or HeldRead(SUPABASE_SCHEDULE, code=SourceErrorCode.UNAVAILABLE.value)
        health = now.backend
        if health is None:
            return failed_backend_card(now.code, source_label=SOURCE_LABEL)
        card = backend_card(health, source_label=SOURCE_LABEL, schedule=SUPABASE_SCHEDULE, now=clock())
        if now.failures and not card.freshness.usable:
            return failed_backend_card(now.code, source_label=SOURCE_LABEL)
        return card

    return make


def supabase_portfolio(  # noqa: PLR0913  # the base, the list, and the injectable outside world
    base: Portfolio,
    listed: Mapping[str, SupabaseProject],
    env: Mapping[str, str],
    *,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None = None,
    reads: list[Reread] | None = None,
    held: HeldReads | None = None,
) -> Portfolio:
    """``base`` with each listed project's real Backend card, after saying how each one stood.

    Given ``reads``, its next reads are added there; ``held`` keeps each read for the backend watch.
    """
    print(f"dashboard: reading {len(listed)} Supabase projects (read-only)...")
    source = SupabaseReads(listed, env, clock=clock, transport=transport, held=held)
    asyncio.run(source.tick())
    for project, entry in listed.items():
        now = source.of(project)
        health = None if now is None else now.backend
        if health is not None:
            down = len(health.services) - health.healthy_services
            print(f"dashboard: {project}: Supabase {health.state.value}, {down} unhealthy services.")
        elif not env.get(entry.token_env, "").strip():
            print(
                f"dashboard: {project}: {entry.token_env} is not set, so its Supabase project was not read."
            )
        else:
            code = SourceErrorCode.UNAVAILABLE.value if now is None else now.code
            said = explain(code, vendor="Supabase")
            print(f"dashboard: {project}: Supabase could not be read ({code}). {said.fix}")
    if reads is not None:
        reads.append(Reread("Supabase", source.tick, every=TICK, quiet=True))

    def maker(project: str) -> CardMaker:
        return supabase_maker(lambda: source.of(project), clock)

    return OverlayPortfolio(base, {(project, CARD_ID): maker(project) for project in listed})


def supabase_list(path: Path | None, projects: Collection[str]) -> dict[str, SupabaseProject]:
    """The local list given with ``--supabase`` (empty without one); a broken list is said and raised."""
    if path is None:
        return {}
    log = get_logger("agentzaaheen.settings")
    try:
        found = load_supabase(path, projects)
    except SupabaseListError as exc:
        print(f"dashboard: {exc}.")  # the exact rule, on the console only: it can quote the file
        say(log, "settings_refused", setting="Supabase")
        raise ListNotUsableError from None
    say(log, "settings_loaded", setting="Supabase", entries=len(found))
    return found
