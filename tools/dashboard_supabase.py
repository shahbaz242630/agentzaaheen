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
from agentzaaheen.core.runner.connections import READ_LIMIT_S, STATE_EVERY, STATE_LIMIT_S
from agentzaaheen.core.runner.pacing import Elapsed, NotAskedError, Pace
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

# Read in full at start and every 5 minutes, and only the state each ``TICK`` in between: a project can pause
# by itself, and an hour was too slow to hear of it. A full read is about five requests, a state read one.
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
    """Reads each listed project: in full every 5 minutes, and only its state each :data:`TICK` in between.

    A project is read by one call at a time (:meth:`tick` ends before the next begins), the projects beside
    each other; whatever goes wrong in one, the others are read. After "too many requests" that endpoint of
    that project waits (``core.runner.pacing``). A read that fails keeps the last good one; :attr:`held`
    knows how each stands. All of it is timed by what has really passed, never by the clock on the wall.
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
        self._elapsed = Elapsed(clock)
        self._pace = Pace(supabase.SOURCE, self._elapsed)
        self._full_at: dict[str, timedelta] = {}  # when each project's last full read was begun
        self._log = get_logger("agentzaaheen.supabase")

    async def tick(self) -> int:
        """Read what is due of every project; how many could not be read in full the last time."""
        now, elapsed = self._clock(), self._elapsed.now()
        few = asyncio.Semaphore(AT_ONCE)

        async def one(project: str) -> None:
            async with few:
                await self._read(project, now, elapsed)

        await asyncio.gather(*(one(project) for project in self._listed))
        return sum(1 for project in self._listed if (h := self.of(project)) is not None and h.failures)

    def of(self, project: str) -> HeldRead | None:
        """How ``project`` stands (``None``: not listed, or not read yet)."""
        return self.held.of(project, supabase.SOURCE)

    async def _read(self, project: str, now: datetime, elapsed: timedelta) -> None:
        """One project's read that is due. Never raises: one project's trouble is only its own."""
        last = self._full_at.get(project)
        # Due a little early, so ticks that run a few seconds late never stretch five minutes to six.
        if last is None or elapsed - last >= SUPABASE_SCHEDULE - TICK / 2:
            self._full_at[project] = elapsed
            read = await self._full(project, now)
            if read is not None:
                self.held.add({project: read}, now)
            return
        state = await self._state(project, now)
        if state is not None:
            self.held.saw(project, state)

    async def _full(self, project: str, now: datetime) -> BackendHealth | str | None:
        """One full read: the health, or its failure's reason code; ``None``: nothing was asked (a pause)."""
        entry = self._listed[project]
        key = self._key(entry)
        if key is None:
            return SourceErrorCode.AUTH.value
        try:
            async with asyncio.timeout(READ_LIMIT_S), self._client(key) as http:
                paced = self._pace.reader(http, project)
                return await supabase.SupabaseSource(paced, entry.ref, unused=entry.unused).fetch(now=now)
        except TimeoutError:
            return SourceErrorCode.UNAVAILABLE.value
        except NotAskedError:
            return None
        except SourceError as exc:
            return exc.reason_code
        except Exception as exc:  # noqa: BLE001  # one odd answer must never stop the other projects' reads
            held = self.of(project)
            say(self._log, "connector_read_crashed", source=supabase.SOURCE, project=project,
                kind=type(exc).__name__, attempt=1 + (0 if held is None else held.failures))  # fmt: skip
            return SourceErrorCode.BAD_RESPONSE.value

    async def _state(self, project: str, now: datetime) -> BackendState | None:
        """Only the project's state; ``None`` when it could not be read: the full read judges that."""
        entry = self._listed[project]
        key = self._key(entry)
        if key is None:
            return None
        try:
            async with asyncio.timeout(STATE_LIMIT_S), self._client(key) as http:
                paced = self._pace.reader(http, project)
                return await supabase.SupabaseSource(paced, entry.ref).state(now=now)
        except NotAskedError:
            return None
        except Exception as exc:  # noqa: BLE001  # a state not read is soon read again
            say(self._log, "connector_state_unread", source=supabase.SOURCE, project=project,
                kind=type(exc).__name__)  # fmt: skip
            return None

    def _key(self, entry: SupabaseProject) -> str | None:
        raw = self._env.get(entry.token_env, "").strip()
        return raw if raw and raw.isascii() and raw.isprintable() and " " not in raw else None

    def _client(self, key: str) -> JsonClient:
        return JsonClient(
            supabase.BASE_URL,
            policy=NetPolicy(allowed_hosts=supabase.ALLOWED_HOSTS, retry_busy=False),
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
