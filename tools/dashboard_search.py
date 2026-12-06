"""``web.search``'s order of services and their monthly counts (F15): Exa, then Tavily, then our SearXNG.

The owner approved (5 Dec 2026) two outside search services on their free tiers, tried before our own
SearXNG on the server, whose results are weak:

1. **Exa** (``--exa-key-env NAME``),
2. **Tavily** (``--tavily-key-env NAME``),
3. **our own SearXNG**, through the tunnel, on the search job's model host, only when ``data_allowed``
   says the host may have the words (ADR-046; our own server, as before).

A service with no key is passed over, so without keys nothing changes. A service that fails (too slow,
down, rate-limited, refused, an odd answer) is passed over for that one search and the next is tried; if
none gives results the search fails as it did before.

Each outside service has a monthly allowance (``--exa-monthly-cap``, default 1000;
``--tavily-monthly-cap``, default 900), set under its free tier. A call is counted **when it is sent**
(before the answer, so a failed call still counts) and the count is saved first, so a restart never
forgets it. Counts start again on the 1st of each calendar month (UTC). A service whose count reached
its allowance is passed over until the month ends.

The counts live in one small JSON file (``--search-usage``, by default ``search/usage.json`` in the
AgentZaaheen folder under LocalAppData), written whole to a side file and then swapped in, so a crash
never leaves half a file. A file instead of the laptop database because the outside services need no
database (the dashboard can search without ``--switches`` set up for them), the data is two numbers and
a month, and only this one dashboard process writes it. A file that cannot be read or written stops the
outside services (never our own SearXNG) until it can: a count we cannot trust could overrun an
allowance.

Nothing about a search is kept or logged but the service's name, counts and times: never the words, a
result or a key.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from enum import StrEnum
from pathlib import Path

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.model import SEARXNG, SearchResult, check_query
from agentzaaheen.core.net.web_search import EXA, EXA_SERVICE, TAVILY, TAVILY_SERVICE, KeyedSearch
from agentzaaheen.core.sdk import get_logger, say
from tools.dashboard_sources import Clock, usable_secret

# The same folder as the laptop's logs and start script (%LOCALAPPDATA%\AgentZaaheen, no space).
USAGE_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AgentZaaheen" / "search" / "usage.json"
EXA_MONTHLY_CAP = 1000
TAVILY_MONTHLY_CAP = 900
MAX_MONTHLY_CAP = 100_000
_SEARCH_OPERATION = "web.search"

Search = Callable[[str], Awaitable[Sequence[SearchResult]]]


class Taken(StrEnum):
    """Whether one more call to a service may be sent this month."""

    YES = "yes"
    USED_UP = "used_up"
    UNREADABLE = "unreadable"


class SearchUsage:
    """Each outside search service's calls this calendar month (UTC), kept in one JSON file.

    The file holds ``{"month": "2026-12", "used": {"exa": 12, "tavily": 0}}``. Only counts and the
    month: never the words searched.
    """

    def __init__(self, path: Path, clock: Clock) -> None:
        self._path = path
        self._clock = clock
        self._lock = asyncio.Lock()
        self._log = get_logger("agentzaaheen.dashboard.search")

    @property
    def path(self) -> Path:
        """Where the counts are kept."""
        return self._path

    async def take(self, service: str, allowance: int) -> tuple[Taken, int]:
        """Count one more call to ``service`` if it is under ``allowance`` this month; the count after."""
        async with self._lock:
            month = self._clock().astimezone(UTC).strftime("%Y-%m")
            used = self._read(month)
            if used is None:
                return Taken.UNREADABLE, 0
            count = used.get(service, 0)
            if count >= allowance:
                return Taken.USED_UP, count
            used[service] = count + 1
            if not self._write(month, used):
                return Taken.UNREADABLE, count
            return Taken.YES, count + 1

    def _read(self, month: str) -> dict[str, int] | None:
        """This month's counts (none if the file is new or from an earlier month); ``None`` if unreadable."""
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError:
            say(self._log, "web_search_usage_unreadable", action="read")
            return None
        try:
            saved = json.loads(raw)
        except (json.JSONDecodeError, RecursionError):
            saved = None
        used = saved.get("used") if isinstance(saved, dict) else None
        if (
            not isinstance(saved, dict)
            or not isinstance(saved.get("month"), str)
            or not isinstance(used, dict)
            or not all(
                isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0
                for k, v in used.items()
            )
        ):
            say(self._log, "web_search_usage_unreadable", action="read")
            return None
        if saved["month"] != month:  # a new month: every count starts again
            return {}
        return dict(used)

    def _write(self, month: str, used: Mapping[str, int]) -> bool:
        """Save the counts whole: to a side file first, then swapped in (never half a file)."""
        side = self._path.with_name(self._path.name + ".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with side.open("w", encoding="utf-8", newline="") as out:
                json.dump({"month": month, "used": dict(sorted(used.items()))}, out)
                out.flush()
                os.fsync(out.fileno())
            side.replace(self._path)
        except OSError:
            say(self._log, "web_search_usage_unreadable", action="saved")
            return False
        return True


@dataclass(frozen=True)
class Service:
    """One search service in the order: how to ask it (``None`` if not set up) and its monthly allowance."""

    name: str
    search: Search | None
    allowance: int | None  # ``None``: no monthly count (our own SearXNG)
    off_reason: str  # why it is not set up, in the log line: ``no_key`` or ``no_private_search_host``


class SearchChain:
    """Asks each service in turn until one gives results; fails plainly if none does."""

    def __init__(self, services: Sequence[Service], usage: SearchUsage) -> None:
        self._services = tuple(services)
        self._usage = usage
        self._log = get_logger("agentzaaheen.dashboard.search")

    @property
    def services(self) -> tuple[Service, ...]:
        """The services, in the order they are tried."""
        return self._services

    async def search(self, words: str) -> Sequence[SearchResult]:
        """Up to 8 results for ``words`` from the first service that gives them."""
        try:
            words = check_query(words)  # refused once here, not once per service
        except NetError as exc:
            raise exc.at(_SEARCH_OPERATION, 1, 1) from None
        failed: NetError | None = None
        for service in self._services:
            if service.search is None:
                say(self._log, "web_search_service_off", source=service.name, reason=service.off_reason)
                continue
            if service.allowance is not None and not await self._counted(service.name, service.allowance):
                continue
            try:
                return await service.search(words)
            except NetError as exc:
                failed = exc
                say(self._log, "web_search_moved_on", source=service.name, code=exc.net_code.value)
        say(self._log, "web_search_none_answered")
        if failed is not None:
            raise failed
        nothing = NetError(NetErrorCode.UNAVAILABLE, "no search service could be used")
        raise nothing.at(_SEARCH_OPERATION, 1, 1)

    async def _counted(self, name: str, allowance: int) -> bool:
        """Count one call to ``name`` before it is sent; ``False`` (said why) if it may not be sent."""
        taken, count = await self._usage.take(name, allowance)
        if taken is Taken.USED_UP:
            say(self._log, "web_search_allowance_used", source=name, count=count, allowance=allowance)
        return taken is Taken.YES


def add_search_options(parser: argparse.ArgumentParser) -> None:
    """The outside search services' options: their keys, monthly allowances and the counts' file."""
    parser.add_argument(
        "--exa-key-env", help="env var holding the Exa search key (web.search tries Exa first)"
    )
    parser.add_argument(
        "--tavily-key-env", help="env var holding the Tavily search key (web.search tries Tavily second)"
    )
    parser.add_argument(
        "--exa-monthly-cap",
        type=int,
        default=EXA_MONTHLY_CAP,
        help="Exa searches allowed each calendar month (UTC), under its free tier "
        f"(default {EXA_MONTHLY_CAP})",
    )
    parser.add_argument(
        "--tavily-monthly-cap",
        type=int,
        default=TAVILY_MONTHLY_CAP,
        help="Tavily searches allowed each calendar month (UTC), under its free tier "
        f"(default {TAVILY_MONTHLY_CAP})",
    )
    parser.add_argument(
        "--search-usage",
        type=Path,
        default=USAGE_FILE,
        help="the file keeping this month's Exa and Tavily search counts",
    )


def caps_usable(ns: argparse.Namespace) -> bool:
    """Whether both monthly caps are 0 to :data:`MAX_MONTHLY_CAP` (said if not)."""
    if all(0 <= cap <= MAX_MONTHLY_CAP for cap in (ns.exa_monthly_cap, ns.tavily_monthly_cap)):
        return True
    print(f"dashboard: --exa-monthly-cap and --tavily-monthly-cap are each 0 to {MAX_MONTHLY_CAP}.")
    return False


def search_chain(
    ns: argparse.Namespace,
    env: Mapping[str, str],
    ours: Search | None,
    *,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None = None,
) -> SearchChain | None:
    """The services in order, or ``None`` when none is set up (so ``web.search`` is not offered)."""
    services: list[Service] = []
    for name, service, key_env, cap in (
        (EXA, EXA_SERVICE, ns.exa_key_env, ns.exa_monthly_cap),
        (TAVILY, TAVILY_SERVICE, ns.tavily_key_env, ns.tavily_monthly_cap),
    ):
        key = _key(env, key_env, name)
        search = None if key is None else KeyedSearch(service, _source(key), transport=transport).search
        services.append(Service(name, search, cap, "no_key"))
    return _chain(services, ours, ns.search_usage, clock)


def _chain(services: list[Service], ours: Search | None, usage: Path, clock: Clock) -> SearchChain | None:
    services = [*services, Service(SEARXNG, ours, None, "no_private_search_host")]
    if all(s.search is None for s in services):
        return None
    on = [s.name for s in services if s.search is not None]
    print(f"dashboard: web.search tries {', then '.join(on)}.")
    return SearchChain(services, SearchUsage(usage.expanduser(), clock))


def _key(env: Mapping[str, str], key_env: str | None, name: str) -> SecretStr | None:
    """The key in the named environment variable, if it holds a usable one (said if it does not)."""
    if not key_env:
        return None
    raw = env.get(key_env, "").strip()
    if not raw or not usable_secret(raw):
        print(f"dashboard: the environment variable {key_env} holds no usable {name} key; {name} is off.")
        return None
    return SecretStr(raw)


def _source(key: SecretStr) -> Callable[[], Awaitable[SecretStr]]:
    async def opened() -> SecretStr:
        return key

    return opened
