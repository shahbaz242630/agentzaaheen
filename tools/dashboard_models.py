"""The laptop's model hosts: the one-time import, the resolver at start, and how a call reaches a host.

Split from ``tools.dashboard`` so it stays wiring only (ADR-046).

- At start, with the laptop database, :func:`import_model_url` writes the
  address given with ``--model-url`` as the tenant's first model host, once
  (the policy layer decides the row and audits it), with the trust today's
  rule gives it (:func:`flag_is_our_server`).
- Then :func:`resolve_model_hosts` reads the tenant's hosts and says which one
  does each job (slice 2): chat, meaning and our own search all use it, and
  every gate asks ``data_allowed`` about it. With no rows, or no database, it
  is exactly what ``--model-url`` meant before.
- :func:`model_reach` and :func:`model_client` turn a resolved host into a
  model client: its address, its upstream model name, and the vault slots its
  row names, each opened for each call (as before).
- :func:`probe_opener` opens the Test's probe (slice 3) with the very same
  slots, and :class:`ModelRetest` re-tests each host once a day
  (:func:`retest_model_hosts`), keeping each result on its row.

:class:`LaptopModelHosts` is the read-only route's view of the database.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Protocol
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net import (
    AccessSource,
    AccessToken,
    KeySource,
    ModelClient,
    ModelProbe,
    NetError,
    check_model_url,
)
from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.policy import (
    HostSummary,
    ModelHost,
    ModelRoutes,
    from_model_url,
    import_model_host,
    read_routes,
)
from agentzaaheen.core.policy.model_hosts import ACCESS_REF, KEY_REF
from agentzaaheen.core.policy.model_routes import NO_ROUTES
from agentzaaheen.core.policy.model_test import ModelHostTest, Probe, ProbeOpener, retest_hosts
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, get_logger, say
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError
from tools.dashboard_switches import LaptopSwitches
from tools.laptop_db import LAPTOP_TENANT

LOOPBACK_HTTP = "http://127.0.0.1:"  # the laptop's own model: the only plain http the model client accepts
# Back-compat only (ADR-046 slice 2): ``--model-url`` may still name our own server, and over https the
# model client may still reach only it, as before. The address rules widen in slice 3, and the name
# leaves the code with ``--model-url`` in slice 9; the core itself no longer names any host.
OUR_MODEL_HOST = "llm.agentzaaheen.com"
CHAT_TIMEOUT_S = 180.0  # one chat answer: a long prompt on a server's CPU takes minutes
RETEST_FIRST_AFTER_S = 5 * 60.0  # the first re-test round, once the start has settled
RETEST_EVERY_S = 60 * 60.0  # then hourly: each host is tested when its last test is 23 hours old

Clock = Callable[[], datetime]


def clean_model_url(model_url: str) -> str | None:
    """The address as the model client cleans it (scheme, host, port), or ``None`` if it refuses it.

    Any https host is accepted here (the model client itself reaches only our server); the rules on
    credentials, paths, ports and plain http are the client's own.
    """
    try:
        host = urlsplit(model_url).hostname or ""
        return check_model_url(model_url, frozenset({host}))
    except (NetError, ValueError):  # ValueError: a port that is not a number
        return None


def flag_is_our_server(model_url: str | None) -> bool:
    """Today's rule for what ``--model-url`` means: our own server through the tunnel (https to its host).

    Used only to read the flag (the import's trust, and the routes when there are no rows). Whether data
    may go to a host is ``data_allowed``'s answer, never this.
    """
    if not model_url:
        return False
    parts = urlsplit(model_url)
    return parts.scheme == "https" and parts.hostname == OUR_MODEL_HOST


def flag_routes(model_url: str | None, clock: Clock) -> ModelRoutes:
    """What ``--model-url`` meant before there were rows: the host the import writes, or no model at all.

    An address the model client refuses is kept as it was given (as ``cloud``), so building the chat
    still refuses it and says why, as before.
    """
    if not model_url:
        return NO_ROUTES
    ours = flag_is_our_server(model_url)
    base = clean_model_url(model_url)
    return from_model_url(
        base or model_url,
        private=base is not None and (ours or base.startswith(LOOPBACK_HTTP)),
        search=base is not None and ours,
        now=clock(),
    )


def import_model_url(
    url: SecretStr | None,
    tenant_id: UUID,
    model_url: str | None,
    *,
    clock: Clock,
) -> bool:
    """Write ``model_url`` as the tenant's first model host if it has none; True if written now.

    Nothing to do without the database (``url``) or an address. It is ``private`` for our own server
    (today's rule) and for the laptop's own model. A refused address or a database that cannot be used
    is said and skipped: the start goes on, and the import is tried again next time.
    """
    if url is None or not model_url:
        return False
    log = get_logger("agentzaaheen.model_hosts")
    base = clean_model_url(model_url)
    if base is None:
        say(log, "model_host_import_skipped", reason="the model client does not accept that address")
        return False
    ours = flag_is_our_server(model_url)

    async def write() -> bool:
        db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
        try:
            return await import_model_host(
                db,
                tenant_id,
                base,
                private=ours or base.startswith(LOOPBACK_HTTP),
                search=ours,
                now=clock(),
            )
        finally:
            await db.close()

    try:
        return asyncio.run(write())
    except StoreError as exc:
        reason = f"the laptop database could not be used ({exc.code.value})"
        say(log, "model_host_import_skipped", reason=reason)
        return False


def resolve_model_hosts(
    url: SecretStr | None,
    tenant_id: UUID,
    model_url: str | None,
    *,
    clock: Clock,
) -> ModelRoutes:
    """:func:`model_routes`, at start (outside any event loop)."""
    return asyncio.run(model_routes(url, tenant_id, model_url, clock=clock))


async def model_routes(
    url: SecretStr | None,
    tenant_id: UUID,
    model_url: str | None,
    *,
    clock: Clock,
) -> ModelRoutes:
    """Which host does each job: the tenant's own rows, or ``--model-url`` when there are none.

    Without the database, or when it cannot be read, or while the tenant has no host doing any job, it
    is exactly what the flag meant before. Once the rows decide, a ``--model-url`` naming another
    address is said and not used (the flag only wrote the first host).
    """
    fallback = flag_routes(model_url, clock)
    if url is None:
        return fallback
    log = get_logger("agentzaaheen.model_hosts")
    try:
        db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
        try:
            routes = await read_routes(db, tenant_id)
        finally:
            await db.close()
    except StoreError as exc:
        say(log, "model_hosts_unreadable", code=exc.code.value)
        return fallback
    if routes is None:
        return fallback
    chat = routes.chat
    if model_url and (chat is None or clean_model_url(model_url) != chat.base_url):
        say(log, "model_url_ignored", host=urlsplit(model_url).hostname or "", model=_label(chat))
    say(
        log,
        "model_hosts_resolved",
        model=_label(chat),
        host="" if chat is None else chat.host,
        kind="none" if chat is None else chat.trust,
    )
    return routes


def _label(host: ModelHost | None) -> str:
    return "none" if host is None else host.label


_NOT_YET = "this laptop opens only today's two model slots until the Models page (ADR-046 slice 4)"


async def _unopened_token() -> AccessToken:
    """A token slot this laptop cannot open yet: each call stops as ``net.auth`` before anything is sent."""
    raise SourceError(SourceErrorCode.AUTH, _NOT_YET)


async def _unopened_key() -> SecretStr:
    """A key slot this laptop cannot open yet: each call stops as ``net.auth`` before anything is sent."""
    raise SourceError(SourceErrorCode.AUTH, _NOT_YET)


class ModelSlots(Protocol):
    """Where today's two model slots are opened, one call at a time (``LaptopSwitches``, or the vault)."""

    async def server_token(self) -> AccessToken:
        """The Cloudflare Access token; raises ``SourceError`` when it cannot be opened."""
        ...

    async def model_key(self) -> SecretStr:
        """The server model's key; raises ``SourceError`` when it cannot be opened."""
        ...


def host_slots(host: ModelHost, slots: ModelSlots) -> tuple[AccessSource | None, KeySource | None]:
    """The token and key sources the host's row names: today's two slots, or ones that stop the call.

    One place for the model client and the Test's probe, so the Test sends exactly what a call sends.
    """
    access: AccessSource | None = None
    key: KeySource | None = None
    if host.access_ref is not None:
        access = slots.server_token if host.access_ref == ACCESS_REF else _unopened_token
    if host.key_ref is not None:
        key = slots.model_key if host.key_ref == KEY_REF else _unopened_key
    return access, key


def model_reach(
    host: ModelHost, switches: ModelSlots | None
) -> tuple[frozenset[str], AccessSource | None, KeySource | None]:
    """The https host a model client may reach, and the token and key the host's row names.

    Over https only our own server may be reached by the chat (the Test's own address rules are wider,
    and reach live routing in slice 4); each slot is opened for each call, and with no database none
    is, so the call is refused. Plain http (the laptop's own model) carries nothing. Today's two slots
    are opened as before; a slot no row could name until the Models page (slice 4) stops the call as
    ``net.auth``.
    """
    if urlsplit(host.base_url).scheme != "https":
        return frozenset(), None, None
    allowed = frozenset({OUR_MODEL_HOST})
    if switches is None:
        return allowed, None, None
    access, key = host_slots(host, switches)
    return allowed, access, key


def probe_opener(
    slots: ModelSlots | None,
    *,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver = resolve,
) -> ProbeOpener:
    """Opens the Test's probe for a host: its address checked and pinned, its row's token and key.

    The same slots a model call opens (:func:`host_slots`). Without ``slots`` (a dry run with no
    database), a host whose row names a slot is refused as ``net.auth`` before anything is sent.
    """

    async def open_probe(host: ModelHost) -> Probe:
        unopened = (_unopened_token if host.access_ref else None, _unopened_key if host.key_ref else None)
        access, key = unopened if slots is None else host_slots(host, slots)
        return await ModelProbe.open(
            host.base_url,
            trust=host.trust,
            access=access,
            model_key=key,
            resolver=resolver,
            transport=transport,
        )

    return open_probe


async def retest_model_hosts(
    switches: LaptopSwitches,
    *,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver = resolve,
) -> int:
    """One round of the daily re-test on the laptop database: each due host tested and its result kept."""
    db = await switches.database()
    test = ModelHostTest(probe_opener(switches, transport=transport, resolver=resolver), clock=clock)
    return await retest_hosts(db, LAPTOP_TENANT, test, now=clock())


class ModelRetest:
    """The daily re-test of the model hosts: a round soon after start, then hourly (each host once a day)."""

    def __init__(
        self,
        retest: Callable[[], Awaitable[int]],
        *,
        first_after_s: float = RETEST_FIRST_AFTER_S,
        every_s: float = RETEST_EVERY_S,
    ) -> None:
        self._retest = retest
        self._first_after_s = first_after_s
        self._every_s = every_s
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.model_hosts")

    async def round(self) -> None:
        """One round; a failure is logged, never raised."""
        try:
            await self._retest()
        except Exception as exc:  # noqa: BLE001  # a failed round must never end the re-tests
            say(self._log, "model_hosts_retest_failed", kind=type(exc).__name__)

    async def start(self) -> None:
        """Start the rounds (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop the rounds."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        await asyncio.sleep(self._first_after_s)
        while True:
            await self.round()
            await asyncio.sleep(self._every_s)


def model_client(
    host: ModelHost,
    switches: ModelSlots | None,
    *,
    timeout_s: float,
    transport: httpx.AsyncBaseTransport | None,
) -> ModelClient:
    """A model client for ``host``: its address, its upstream model name, its slots. Raises ``NetError``."""
    hosts, access, key = model_reach(host, switches)
    return ModelClient(
        host.base_url,
        model=host.upstream_model,
        allowed_hosts=hosts,
        access=access,
        model_key=key,
        timeout_s=timeout_s,
        transport=transport,
    )


class LaptopModelHosts:
    """The model hosts route's view of the laptop database (opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def read(self) -> list[HostSummary]:
        """Every host that is not removed, oldest first."""
        return await self._switches.model_hosts()
