"""The laptop's model hosts: the one-time import, the resolver at start, and how a call reaches a host.

Split from ``tools.dashboard`` so it stays wiring only (ADR-046).

- At start, with the laptop database, :func:`import_model_url` writes the
  address given with ``--model-url`` as the tenant's first model host, once
  (the policy layer decides the row and audits it), with the trust today's
  rule gives it (:func:`flag_is_our_server`). An install whose meaning model
  and search answer at their own addresses (our server: llama-server for chat
  on one loopback port, a second one for meaning, SearXNG on a third) gives
  them with ``--embed-url`` and ``--search-url`` (:class:`OwnAddresses`):
  each is written as its own host doing only that job, in the same one-time
  import, with the same trust rule (loopback http, or our server, is
  private). After that Customize → Models decides, so moving a job to another
  machine is a change on that page, never in code. The one exception: a host
  the importer wrote and nobody changed follows a new address in the start-up
  settings when its trust and key stay the same (ADR-047 slice 5d: our
  server's model servers seen from inside the bundle, ``host.docker.internal``).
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

Slice 4 (Customize → Models):

- A host added on the page names its own vault slots (``model-<host id>``);
  :func:`host_slots` opens them for each call, and the chat may reach such a
  host over https by its own name (:func:`model_reach`).
- The Test's probe applies the strict address rules to a known cloud and a
  customer's-own-machine rules to anything else (``probe_trust``), whatever the
  row's data trust; :func:`host_opener` also tests values not saved yet, with
  the key pasted (held only for that test).
- :class:`LiveGate` asks ``data_allowed`` **at the moment of use**, against the
  rows as they are now: folder passages and ``folder.search``, our own search,
  email triage (:class:`GatedClassifier`) and ``email.read``
  (:func:`gated_tools`). A host whose test went stale or was refused, that lost
  its trust, or whose job moved closes at once; a fresh pass opens without a
  restart. It also says which host a folder's Our server approval is for.

:class:`LaptopModelHosts` is the Models routes' view of the database, acting as
the signed-in person.

Slice 6 (the model map's levels on the owner's hosts): :func:`host_door` opens
the door a level's call goes through: the OpenAI door (``core.net.OpenAIDoor``)
for any OpenAI-compatible host and for ``api.openai.com``, its address checked
and pinned on every call with the same rules as the Test's probe, or the one
Claude door for the Anthropic kind; the key and token its row names, opened
for each call. :func:`level_hosts` is the gateway's ``LevelHosts``: which host
does each level, read from the rows at the moment of each ask.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from typing import Protocol
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.llm_gateway import ClaudeDoor
from agentzaaheen.core.net import (
    AccessSource,
    AccessToken,
    ClaudeClient,
    KeySource,
    ModelClient,
    ModelProbe,
    NetError,
    OpenAIDoor,
    check_model_url,
)
from agentzaaheen.core.net.host_gateway import HOST_GATEWAY_NAME, GatewaySource, this_machine
from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.policy import (
    HostData,
    HostDraft,
    HostSummary,
    HostVerdict,
    JobAddress,
    ModelHost,
    ModelRoutes,
    RunTools,
    Target,
    from_model_url,
    import_model_host,
    read_routes,
    repoint_model_hosts,
)
from agentzaaheen.core.policy.agent_mcp_tools import McpToolRun
from agentzaaheen.core.policy.model_host_control import (
    ACCESS_NAME,
    KEY_NAME,
    HostSecrets,
    open_host_key,
    slot_of,
)
from agentzaaheen.core.policy.model_hosts import ACCESS_REF, KEY_REF, is_this_machine_http
from agentzaaheen.core.policy.model_routes import (
    CHAT_JOB,
    NO_ROUTES,
    DoorOpener,
    RowLevels,
    allowed_now,
    same_host,
)
from agentzaaheen.core.policy.model_test import (
    HostTestReport,
    ModelHostTest,
    Probe,
    ProbeOpener,
    retest_hosts,
)
from agentzaaheen.core.policy.model_trust import probe_trust, tie_of
from agentzaaheen.core.policy.server_token import ServiceToken, token_source
from agentzaaheen.core.runner.email_triage import DATA_CLOSED, Classifier, ModelFailure
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, get_logger, say
from agentzaaheen.core.sdk.email_triage import ModelVerdict
from agentzaaheen.core.store import Database, DatabaseSettings, HostTie, ModelJob, StoreError
from tools.dashboard_switches import LaptopSwitches
from tools.laptop_db import LAPTOP_TENANT

# Back-compat only (ADR-046 slice 2): ``--model-url`` may still name our own server, and over https the
# model client may still reach only it, as before. The address rules widen in slice 3, and the name
# leaves the code with ``--model-url`` in slice 9; the core itself no longer names any host.
OUR_MODEL_HOST = "llm.agentzaaheen.com"
CHAT_TIMEOUT_S = 180.0  # one chat answer: a long prompt on a server's CPU takes minutes
RETEST_FIRST_AFTER_S = 5 * 60.0  # the first re-test round, once the start has settled
RETEST_EVERY_S = 60 * 60.0  # then hourly: each host is tested when its last test is 23 hours old

Clock = Callable[[], datetime]


def clean_model_url(model_url: str, *, gateway: GatewaySource = this_machine) -> str | None:
    """The address as the model client cleans it (scheme, host, port), or ``None`` if it refuses it.

    Any https host is accepted here (the model client itself reaches only our server); the rules on
    credentials, paths, ports and plain http are the client's own: ``http://host.docker.internal`` only
    inside the bundle's container, where ``gateway`` knows this machine's number (ADR-SEC-018 §6).
    """
    try:
        host = urlsplit(model_url).hostname or ""
        number = gateway() if host == HOST_GATEWAY_NAME else None
        return check_model_url(model_url, frozenset({host}), gateway=number)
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


@dataclass(frozen=True)
class OwnAddresses:
    """``--embed-url`` and ``--search-url``: meaning and search at their own addresses, for the first start.

    Our server runs the chat model, the meaning model and SearXNG on three loopback ports (through the
    tunnel one https address served all three). Either may be left out: that job stays with the chat's
    host, as before. ``local_key`` (``--model-key-local``) says the model servers at ``127.0.0.1``
    answer only calls with our server model's key, so the first start names that key's slot on them.
    """

    embed_url: str | None = None
    search_url: str | None = None
    local_key: bool = False

    def embed(self) -> JobAddress | None:
        """The meaning model's own address, with today's trust rule's answer for it."""
        return _job_address(self.embed_url)

    def search(self) -> JobAddress | None:
        """Our own search's (SearXNG) own address, with today's trust rule's answer for it."""
        return _job_address(self.search_url)


NO_OWN = OwnAddresses()


def _job_address(url: str | None) -> JobAddress | None:
    """One job's own address: private on loopback http or our server (today's rule), else cloud.

    An address the model client refuses is kept as given and is never private (the dashboard refuses to
    start with one, so this is only a second guard).
    """
    if not url:
        return None
    base = clean_model_url(url)
    if base is None:
        return JobAddress(url, private=False)
    return JobAddress(base, private=flag_is_our_server(url) or is_this_machine_http(base))


def flag_routes(model_url: str | None, clock: Clock, own: OwnAddresses = NO_OWN) -> ModelRoutes:
    """What ``--model-url`` meant before there were rows: the host the import writes, or no model at all.

    An address the model client refuses is kept as it was given (as ``cloud``), so building the chat
    still refuses it and says why, as before. ``own`` gives meaning and search their own hosts, exactly
    as the import writes them.
    """
    if not model_url:
        return NO_ROUTES
    ours = flag_is_our_server(model_url)
    base = clean_model_url(model_url)
    return from_model_url(
        base or model_url,
        private=base is not None and (ours or is_this_machine_http(base)),
        search=base is not None and ours,
        now=clock(),
        embed=own.embed(),
        searcher=own.search(),
        local_key=own.local_key,
    )


def import_model_url(
    url: SecretStr | None,
    tenant_id: UUID,
    model_url: str | None,
    *,
    clock: Clock,
    own: OwnAddresses = NO_OWN,
) -> bool:
    """Write ``model_url`` as the tenant's first model host if it has none; True if written now.

    Nothing to do without the database (``url``) or an address. It is ``private`` for our own server
    (today's rule) and for the laptop's own model. A refused address or a database that cannot be used
    is said and skipped: the start goes on, and the import is tried again next time. ``own`` gives
    meaning and search their own hosts in the same import (:class:`OwnAddresses`). On every later start
    the importer's own hosts follow these addresses instead (``repoint_model_hosts``: same trust and key
    only; a host the owner changed is left alone); False then too.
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
            at = clock()
            embed, searcher = own.embed(), own.search()
            private = ours or is_this_machine_http(base)
            if await import_model_host(
                db,
                tenant_id,
                base,
                private=private,
                search=ours,
                now=at,
                embed=embed,
                searcher=searcher,
                local_key=own.local_key,
            ):
                return True
            # Not the first start: the importer's own hosts follow the settings (ADR-047 slice 5d).
            await repoint_model_hosts(
                db,
                tenant_id,
                base,
                private=private,
                search=ours,
                now=at,
                embed=embed,
                searcher=searcher,
                local_key=own.local_key,
            )
            return False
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
    own: OwnAddresses = NO_OWN,
) -> ModelRoutes:
    """:func:`model_routes`, at start (outside any event loop)."""
    return asyncio.run(model_routes(url, tenant_id, model_url, clock=clock, own=own))


async def model_routes(
    url: SecretStr | None,
    tenant_id: UUID,
    model_url: str | None,
    *,
    clock: Clock,
    own: OwnAddresses = NO_OWN,
) -> ModelRoutes:
    """Which host does each job: the tenant's own rows, or ``--model-url`` (and ``own``) when there are none.

    Without the database, or when it cannot be read, or while the tenant has no host doing any job, it
    is exactly what the flag meant before. Once the rows decide, a ``--model-url`` naming another
    address is said and not used (the flag only wrote the first host).
    """
    fallback = flag_routes(model_url, clock, own)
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


_NOT_KNOWN = "this laptop does not know that model host's key slot"


async def _unopened_token() -> AccessToken:
    """A token slot this laptop cannot open: each call stops as ``net.auth`` before anything is sent."""
    raise SourceError(SourceErrorCode.AUTH, _NOT_KNOWN)


async def _unopened_key() -> SecretStr:
    """A key slot this laptop cannot open: each call stops as ``net.auth`` before anything is sent."""
    raise SourceError(SourceErrorCode.AUTH, _NOT_KNOWN)


class ModelSlots(Protocol):
    """Where a model host's slots are opened, one call at a time (``LaptopSwitches``, or the vault)."""

    async def server_token(self) -> AccessToken:
        """The Cloudflare Access token; raises ``SourceError`` when it cannot be opened."""
        ...

    async def model_key(self) -> SecretStr:
        """The server model's key; raises ``SourceError`` when it cannot be opened."""
        ...

    async def model_host_secret(self, host_id: UUID, name: str) -> SecretStr:
        """A host's own sealed secret (``model-<host id>`` / ``name``); raises ``SourceError`` if unopened."""
        ...


class _HostSlot:
    """One of a host's own slots, opened through the switches for one call (never kept)."""

    ready = True

    def __init__(self, slots: ModelSlots, host_id: UUID, name: str) -> None:
        self._slots = slots
        self._host_id = host_id
        self._name = name

    async def open(self) -> SecretStr:
        return await self._slots.model_host_secret(self._host_id, self._name)

    async def save(self, secret: SecretStr) -> None:  # pragma: no cover  # only ever opened here
        del secret
        raise SourceError(SourceErrorCode.AUTH, "a model host's key is saved on the Models page")


def _own_slot(slots: ModelSlots, ref: str, name: str) -> _HostSlot | None:
    """The host's own slot ``ref`` names, if it is one of its own and of the right kind."""
    found = slot_of(ref)
    if found is None or found[1] != name:
        return None
    return _HostSlot(slots, found[0], name)


def host_slots(host: ModelHost, slots: ModelSlots) -> tuple[AccessSource | None, KeySource | None]:
    """The token and key sources the host's row names: today's two slots, the host's own, or ones that stop.

    One place for the model client and the Test's probe, so the Test sends exactly what a call sends.
    """
    access: AccessSource | None = None
    key: KeySource | None = None
    if host.access_ref is not None:
        own_token = _own_slot(slots, host.access_ref, ACCESS_NAME)
        if host.access_ref == ACCESS_REF:
            access = slots.server_token
        elif own_token is not None:
            access = token_source(own_token)
        else:
            access = _unopened_token
    if host.key_ref is not None:
        own_key = _own_slot(slots, host.key_ref, KEY_NAME)
        if host.key_ref == KEY_REF:
            key = slots.model_key
        elif own_key is not None:
            key = partial(open_host_key, own_key)
        else:
            key = _unopened_key
    return access, key


def model_reach(
    host: ModelHost, switches: ModelSlots | None
) -> tuple[frozenset[str], AccessSource | None, KeySource | None]:
    """The https host a model client may reach, and the token and key the host's row names.

    Over https the chat may reach our own server (``--model-url``'s back-compat) and a host the tenant
    added on the Models page, by its own name (the model client still allows only port 443); each slot
    is opened for each call, and with no database none is, so the call is refused. Plain http (a model
    on this machine, ``127.0.0.1`` only) reaches no named host and carries what its row names: our
    server's own llama-servers answer only calls with their key, and loopback never leaves the machine
    (a row naming Cloudflare's token there is refused by the model client, never sent).
    """
    if urlsplit(host.base_url).scheme != "https":
        if switches is None:
            return frozenset(), None, None
        access, key = host_slots(host, switches)
        return frozenset(), access, key
    added = host.host_id is not None and not host.imported and bool(host.host)
    allowed = frozenset({OUR_MODEL_HOST, host.host}) if added else frozenset({OUR_MODEL_HOST})
    if switches is None:
        return allowed, None, None
    access, key = host_slots(host, switches)
    return allowed, access, key


def _secret_sources(secrets: HostSecrets) -> tuple[AccessSource | None, KeySource | None]:
    """Sources for values pasted for one test (not saved): each hands back what was pasted, nothing more."""
    access: AccessSource | None = None
    key: KeySource | None = None
    if secrets.access_id is not None and secrets.access_secret is not None:
        token = ServiceToken(secrets.access_id, secrets.access_secret)

        async def pasted_token() -> AccessToken:
            return token

        access = pasted_token
    if secrets.api_key is not None:
        pasted = secrets.api_key

        async def pasted_key() -> SecretStr:
            return pasted

        key = pasted_key
    return access, key


def host_opener(
    slots: ModelSlots | None,
    *,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver = resolve,
) -> Callable[[ModelHost, HostSecrets | None], Awaitable[Probe]]:
    """Opens the Test's probe for a host: its address checked and pinned, then its token and key.

    With ``HostSecrets`` (values not saved yet) the pasted ones are sent, to that host only, for that
    test only. With ``None`` the row's own slots are opened (:func:`host_slots`), the very ones a model
    call opens; without ``slots`` (a dry run with no database) a host whose row names a slot is refused
    as ``net.auth`` before anything is sent. The address rules are strict for a known cloud and a
    customer's own machine's for anything else (``probe_trust``).
    """

    async def open_probe(host: ModelHost, secrets: HostSecrets | None) -> Probe:
        if secrets is not None:
            access, key = _secret_sources(secrets)
        elif slots is None:
            access = _unopened_token if host.access_ref else None
            key = _unopened_key if host.key_ref else None
        else:
            access, key = host_slots(host, slots)
        return await ModelProbe.open(
            host.base_url,
            trust=probe_trust(host),
            access=access,
            model_key=key,
            resolver=resolver,
            transport=transport,
        )

    return open_probe


def probe_opener(
    slots: ModelSlots | None,
    *,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver = resolve,
) -> ProbeOpener:
    """Opens the Test's probe for a saved host with its row's own token and key (:func:`host_opener`)."""
    opener = host_opener(slots, transport=transport, resolver=resolver)

    async def open_probe(host: ModelHost) -> Probe:
        return await opener(host, None)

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


def host_door(
    host: ModelHost,
    slots: ModelSlots | None,
    *,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver = resolve,
) -> AbstractAsyncContextManager[ClaudeDoor]:
    """The door one level's call to ``host`` goes through, for its own model name only. Raises ``NetError``.

    The Anthropic kind is the one Claude door; every other host is reached through the OpenAI door, its
    address checked and pinned on each call (strict rules for a known cloud, a customer's own machine's
    for anything else: ``probe_trust``). The key and token are the ones the row names, opened for each
    call; without ``slots`` (no database) a host whose row names one is refused as ``net.auth``.
    """
    if slots is None:
        access: AccessSource | None = _unopened_token if host.access_ref else None
        key: KeySource | None = _unopened_key if host.key_ref else None
    else:
        access, key = host_slots(host, slots)
    models = frozenset({host.upstream_model})
    if host.kind == "anthropic":
        return ClaudeClient(key or _unopened_key, models=models, transport=transport)
    return OpenAIDoor(
        host.base_url,
        trust=probe_trust(host),
        models=models,
        key=key,
        access=access,
        resolver=resolver,
        transport=transport,
    )


def door_opener(
    slots: ModelSlots | None,
    *,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver = resolve,
) -> DoorOpener:
    """Opens :func:`host_door` for each ask, with these slots."""

    def open_door(host: ModelHost) -> AbstractAsyncContextManager[ClaudeDoor]:
        return host_door(host, slots, transport=transport, resolver=resolver)

    return open_door


RoutesNow = Callable[[], Awaitable[ModelRoutes | None]]


def rows_now(switches: LaptopSwitches) -> RoutesNow:
    """Reads the laptop tenant's host rows as they are now (behind the tenant wall)."""

    async def read() -> ModelRoutes | None:
        return await read_routes(await switches.database(), LAPTOP_TENANT)

    return read


def level_hosts(
    switches: LaptopSwitches,
    *,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver = resolve,
) -> RowLevels:
    """The gateway's ``LevelHosts`` on the laptop database: each level's host, read at each ask."""
    return RowLevels(
        rows_now(switches), door_opener(switches, transport=transport, resolver=resolver), clock=clock
    )


class LiveGate:
    """``data_allowed`` asked at the moment of use (ADR-046 slice 4), against the host rows as they are now.

    ``started`` are the routes the clients were built for at start (a call goes to that host, whatever
    the rows say later); ``read`` reads the tenant's rows now (``None``: no database, so the start's
    routes stand). Every answer fails closed: rows that cannot be read, a job that moved, a host that
    was replaced or removed, lost its trust, or whose test went stale or was refused, all say no.
    """

    def __init__(self, started: ModelRoutes, *, clock: Clock, read: RoutesNow | None = None) -> None:
        self._started = started
        self._read = read
        self._clock = clock
        self._log = get_logger("agentzaaheen.model_hosts")

    def connect(self, read: RoutesNow) -> None:
        """Read the rows with this from now on (set once the database is connected)."""
        self._read = read

    async def _routes_now(self) -> ModelRoutes | None:
        if self._read is None:
            return self._started
        try:
            routes = await self._read()
        except StoreError as exc:
            say(self._log, "model_hosts_read_failed", code=exc.code.value)
            return None
        if routes is None:  # no live, assigned host: only --model-url's routes (no rows) still stand
            return self._started if self._started.source == "model_url" else None
        return routes

    async def host(self, job: ModelJob, data_class: HostData) -> ModelHost | None:
        """The host doing ``job`` if data of ``data_class`` may go to it right now, else ``None``."""
        return allowed_now(
            self._started.host_for(job), await self._routes_now(), job, data_class, now=self._clock()
        )

    async def private_chat(self) -> ModelHost | None:
        """The chat's host if customer data may go to it right now (folder passages, email)."""
        return await self.host(CHAT_JOB, "customer_data")

    async def chat_open(self) -> bool:
        """Whether customer data may go to the chat's host right now."""
        return await self.private_chat() is not None

    async def search_open(self) -> bool:
        """Whether search words may go to our own search's host right now."""
        return await self.host("search", "search_words") is not None

    async def chat_tie(self) -> HostTie | None:
        """Which host a folder's Our server approval given now is for: the chat's host, if private.

        Its test need not be fresh for the approval (that is asked each time passages could go); it
        must be the very host the chat uses, as its row is now.
        """
        used = self._started.chat
        routes = await self._routes_now()
        current = None if routes is None else routes.chat
        if used is None or current is None or not same_host(current, used):
            return None
        return tie_of(current)


class GatedClassifier:
    """Email triage's model, asked only while customer data may go to its host (else rules alone decide)."""

    def __init__(self, inner: Classifier, gate: Callable[[], Awaitable[bool]]) -> None:
        self._inner = inner
        self._gate = gate
        self._log = get_logger("agentzaaheen.model_hosts")

    @property
    def label(self) -> str:
        """The model host's label, as records keep it."""
        return self._inner.label

    async def classify(self, ref: UUID, subject: str, body: str | None) -> ModelVerdict | ModelFailure:
        """The model's checked answer, or a failure (tried next round, then L3) when its host is closed."""
        if not await self._gate():
            say(self._log, "model_host_data_closed", use="email triage")
            return ModelFailure("closed", DATA_CLOSED)
        return await self._inner.classify(ref, subject, body)


def gated_tools(
    gate: Callable[[], Awaitable[bool]],
    tools_for: Callable[[UUID], Awaitable[RunTools]],
    *,
    hidden: Collection[str] = (),
) -> Callable[[UUID], Awaitable[RunTools]]:
    """A workspace's customer-data tools (``email.read``), offered and run only while the gate is open.

    Asked when a run starts (no tools while closed) and again at each call (a run that started open
    gets a refusal once it closes). ``hidden``: the services behind them, by name. While closed nobody
    looks whether they are connected, so they are handed on as "could not be checked".
    """
    log = get_logger("agentzaaheen.model_hosts")

    def guarded(run: McpToolRun) -> McpToolRun:
        async def call(args: Mapping[str, object], target: Target | None) -> str:
            if not await gate():
                say(log, "model_host_data_closed", use="an agent's customer-data tool")
                raise SourceError(SourceErrorCode.REFUSED, "customer data may not go to the model host now")
            return await run(args, target)

        return call

    async def offered(workspace_id: UUID) -> RunTools:
        if not await gate():
            return RunTools(linked=dict.fromkeys(hidden))
        found = await tools_for(workspace_id)
        return replace(found, runs={name: guarded(run) for name, run in found.runs.items()})

    return offered


class LaptopModelHosts:
    """The Models routes' view of the laptop database, acting as the person signed in."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def read(self) -> list[HostSummary]:
        """Every host that is not removed, oldest first."""
        return await self._switches.model_hosts()

    async def test(self, draft: HostDraft) -> tuple[HostVerdict, HostTestReport | None]:
        """Test values not saved yet."""
        return await (await self._switches.model_host_control()).test(draft, principal=acting())

    async def retest(self, label: str) -> tuple[HostVerdict, HostTestReport | None]:
        """Test a saved host again and keep the result."""
        return await (await self._switches.model_host_control()).retest(label, principal=acting())

    async def add_options(self, draft: HostDraft) -> dict[str, object]:
        """Windows Hello options to sign adding exactly these values."""
        return await (await self._switches.model_host_control()).add_options(draft)

    async def add(self, draft: HostDraft, credential: dict[str, object] | None) -> HostVerdict:
        """Add the host once signed."""
        return await (await self._switches.model_host_control()).add(draft, credential, principal=acting())

    async def trust_options(self, label: str, attested: bool) -> dict[str, object]:
        """Windows Hello options to sign marking exactly this host private."""
        return await (await self._switches.model_host_control()).trust_options(label, attested=attested)

    async def trust(self, label: str, attested: bool, credential: dict[str, object] | None) -> HostVerdict:
        """Mark the host private once signed (the owner alone)."""
        return await (await self._switches.model_host_control()).trust(
            label, attested=attested, credential=credential, principal=acting()
        )

    async def distrust(self, label: str) -> HostVerdict:
        """Take the host's private trust away."""
        return await (await self._switches.model_host_control()).distrust(label, principal=acting())

    async def assign_options(self, job: str, label: str) -> dict[str, object]:
        """Windows Hello options to sign moving ``job`` to exactly this host."""
        return await (await self._switches.model_host_control()).assign_options(job, label)

    async def assign(self, job: str, label: str, credential: dict[str, object] | None) -> HostVerdict:
        """Move the job once signed."""
        return await (await self._switches.model_host_control()).assign(
            job, label, credential, principal=acting()
        )

    async def remove(self, label: str) -> HostVerdict:
        """Remove a host that does no job."""
        return await (await self._switches.model_host_control()).remove(label, principal=acting())
