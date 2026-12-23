"""Services connected from the dashboard, wired into it (F21 slice 7). Only with ``--switches``.

``tools.dashboard`` calls in here so a customer (or the Chairman) can connect a
service to a project from the Customize page and see its live card with no
restart:

- **The plans.** Each connector whose ``plugin.yaml`` has a ``connect:`` block
  and whose folder has a ``connect.py`` (``CONNECTABLE``, ``HEADERS``,
  ``key_headers``) becomes a :class:`~agentzaaheen.core.policy.ConnectPlan`; its
  host is the first in its manifest's ``egress``. A connector switched off on the
  Customize page is left out (it is not read).
- **Connect.** :class:`~agentzaaheen.core.api.connections.ConnectionsDesk` over
  :func:`~agentzaaheen.core.api.connections.control_maker`: a key is tried with a
  :class:`~agentzaaheen.core.net.ProbeClient` that can send only its two probes,
  signed with Windows Hello, then sealed with the vault's master key.
- **The board.** A :class:`~agentzaaheen.core.api.live.LivePortfolio` laid over
  today's portfolio (the flags' live cards stay), adding each connected
  service's cards (Paddle fills Revenue and Clients from one read; a card it
  fills replaces the flag's card with the same id, so none is shown twice) and
  "Not connected" cards where nothing is connected. Sample
  cards are shown only with ``--demo``.
- **The reader.** A :class:`~agentzaaheen.core.runner.connections.ConnectorManager`
  started with the app and stopped with it: each read opens its key from the
  vault for that read only; the daily re-check runs the write probe again and a
  key that can now write is stopped and pushed to the phone (with an ntfy topic).
  A database that does not answer at start is tried again until it does.
- **No key.** A connector with ``key_format: none`` (uptime) is connected with
  its settings alone; each read goes through a status-only probe limited to the
  connection's own addresses, every one checked public and pinned.
- **The import banner.** The keys the flags name (``--paddle-key-env``,
  ``--stripe-key-env``, ``--github-token-env``, the Supabase list's token variables) can be moved into
  the vault with one Windows Hello touch (``core.policy.connection_import``); the
  server process reads each variable itself. Once a key is in the vault its flag
  is ignored for that card (said at start), and the connection serves it.
- **The saved key.** The Healthchecks read key the Monitoring agent uses (a
  server credential, or the service key saved on Customize and filled in at
  start by ``tools.dashboard_service_keys``) may connect a project's
  Healthchecks card too, with a tag, by the owner with Windows Hello
  (:class:`ServerSavedKeys`); the server reads it from its own environment, so
  it never passes through the browser. For GitHub the saved key is the one that
  covers the project's own repository, from another project's connection
  (``tools.dashboard_saved_keys``), so a repository picked in Add a project works at once.
- **Shared accounts.** One Healthchecks project can hold the checks of every
  product: each project's card shows only its own checks (the reader works it
  out), and the checks that belong to no project are listed for the owner, who
  says which project each belongs to with Windows Hello
  (:class:`~agentzaaheen.core.api.assignments.AssignmentsDesk`); the cards are
  read again at once after a choice.
- **Mailboxes.** A connector with ``key_format: oauth`` (Gmail, ADR-045) is not a
  plan here: the customer signs in with their own OAuth app and the mailbox reader
  polls it (``tools.dashboard_email``); its manifest joins the Connectors grid.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Protocol
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api import Portfolio
from agentzaaheen.core.api.assignments import AssignmentsDesk
from agentzaaheen.core.api.connection_import import ImportOffer, OfferState
from agentzaaheen.core.api.connections import (
    ConnectionsDesk,
    ProjectConnections,
    SavedKey,
    ServiceAbout,
    control_maker,
)
from agentzaaheen.core.api.live import LivePortfolio, Offer
from agentzaaheen.core.api.payment_reads import Statuses
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.broker import KeySealer, open_credential
from agentzaaheen.core.llm_gateway import NameSource
from agentzaaheen.core.net import (
    JsonClient,
    NetPolicy,
    ProbeClient,
    PublicStatusProbe,
    PushClient,
    public_url_problem,
)
from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.policy import (
    AttemptLimiter,
    Channel,
    ConnectorControl,
    ConnectOutcome,
    ConnectPlan,
    ConnectVerdict,
    ImportItem,
    ImportLine,
    KeyImport,
    Principal,
)
from agentzaaheen.core.policy.assignments import AssignmentControl
from agentzaaheen.core.policy.connections import (
    ENVIRONMENT,
    KEY_NAME,
    AddressCheck,
    ProbeOpener,
    recheck_probe,
)
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.reply_names import NoNamesConfirmed
from agentzaaheen.core.registry import Registry
from agentzaaheen.core.registry.connectors import ConnectSpec, read_connect
from agentzaaheen.core.registry.files import ItemError
from agentzaaheen.core.runner.connections import (
    ClientFor,
    ConnectorManager,
    KeylessClientFor,
    Plug,
    StoreLedger,
    UnownedItems,
)
from agentzaaheen.core.runner.email_poll import SenderNames
from agentzaaheen.core.runner.email_triage import Classifier
from agentzaaheen.core.sdk import JsonReader, ProbeKind, ProbeResult, get_logger, probe_failed, say
from agentzaaheen.core.store import (
    ConnectionRow,
    Connections,
    Database,
    DatabaseSettings,
    Scoped,
    StoreError,
    WorkspaceRow,
    WorkspaceRows,
)
from agentzaaheen.core.vault import CredentialSlot, Keyring
from tools.dashboard_email import EmailWiring, oauth_specs
from tools.dashboard_github_keys import CONNECTOR as GITHUB
from tools.dashboard_retry import Sleep, when_ready
from tools.dashboard_saved_keys import SavedGitHub
from tools.dashboard_uptime import ntfy_topic

type Held = frozenset[tuple[str, str]]  # (project slug, connector) pairs whose key is in the vault
type SettingValue = str | tuple[str, ...]
Clock = Callable[[], datetime]

# The project ``--paddle-key-env`` reads (``tools.dashboard_sources.live_portfolio``: Zaaheen's Revenue card).
PADDLE_PROJECT = "zaaheen"
# The project ``--stripe-key-env`` reads (``tools.dashboard_stripe``: Zaaheen's coaching Stripe card).
STRIPE_PROJECT = "zaaheen"
WORKING = frozenset({"live", "failing", "refused_now_writes"})  # a connection whose key is in the vault
_CONNECT_MODULE = "agentzaaheen.plugins.connectors.{id}.connect"


def add_connection_options(parser: argparse.ArgumentParser) -> None:
    """The dashboard's options for connected services."""
    parser.add_argument(
        "--demo",
        action="store_true",
        help="with --switches: keep the sample cards beside the real ones (otherwise only real cards show)",
    )


# ---- the plans ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Connectables:
    """Every connector that can be connected here: its plan, and the plain headers it sends."""

    plans: Mapping[str, ConnectPlan] = field(default_factory=dict)
    headers: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    # Every registry connector's category and one-line description, for the tab's "Add a service" list.
    about: Mapping[str, ServiceAbout] = field(default_factory=dict)

    @property
    def catalogue(self) -> dict[str, ConnectSpec]:
        """Each connector's ``connect:`` block, by id."""
        return {connector: plan.spec for connector, plan in self.plans.items()}


def connect_plans(
    registry: Registry,
    plugins_root: Path,
    *,
    off: frozenset[str] = frozenset(),
    load: Callable[[str], ModuleType] = importlib.import_module,
    address_check: AddressCheck = public_url_problem,
) -> Connectables:
    """A plan for each connector with a ``connect:`` block and a ``connect.py`` (not switched-off ones).

    A connector with no key (``key_format: none``) needs no ``key_headers``; one whose settings name
    addresses to fetch (``public``) gets ``address_check``, which refuses any that is not public.
    """
    plans: dict[str, ConnectPlan] = {}
    headers: dict[str, Mapping[str, str]] = {}
    about = {c.id: ServiceAbout(c.category, c.description) for c in registry.connectors}
    for connector in registry.connectors:
        folder = plugins_root / "connectors" / connector.id
        try:
            spec = read_connect(folder) if folder.is_dir() else None
        except ItemError:  # the registry said why when it loaded
            continue
        if spec is None or spec.uses_oauth:  # a sign-in connector runs no plugin code (tools.dashboard_email)
            continue
        if connector.id in off:
            print(f"dashboard: {spec.display_name} is switched off on the Customize page: not connectable.")
            continue
        try:
            module = load(_CONNECT_MODULE.format(id=connector.id))
            connectable = module.CONNECTABLE
            key_headers = None if spec.keyless else module.key_headers
        except (ImportError, AttributeError):
            print(f"dashboard: {spec.display_name} has a connect block but no usable connect.py: left out.")
            continue
        plain = getattr(module, "HEADERS", None) or {}
        checks = address_check if any(setting.public for setting in spec.settings) else None
        plan = ConnectPlan(connector.id, spec, connectable, connector.hosts[0], address_check=checks)
        plans[connector.id] = plan if key_headers is None else replace(plan, key_headers=key_headers)
        headers[connector.id] = {str(name): str(value) for name, value in dict(plain).items()}
    return Connectables(plans, headers, about)


def public_hosts(spec: ConnectSpec, row: ConnectionRow) -> frozenset[str]:
    """The names in a connection's ``public`` settings: the only hosts its status probe may ask."""
    hosts: set[str] = set()
    for setting in spec.settings:
        if not setting.public:
            continue
        value = row.settings.get(setting.name)
        values = [value] if isinstance(value, str) else value if isinstance(value, list | tuple) else []
        for item in values:
            if isinstance(item, str) and (host := urlsplit(item).hostname):
                hosts.add(host)
    return frozenset(hosts)


def keyless_client(
    found: Connectables, transport: httpx.AsyncBaseTransport | None, resolver: Resolver = resolve
) -> KeylessClientFor:
    """The client for a connection with no key: a status-only probe to its own public addresses, pinned."""

    def client_for(row: ConnectionRow) -> contextlib.AbstractAsyncContextManager[JsonReader]:
        plan = found.plans.get(row.connector)
        if plan is None or not plan.spec.keyless:  # only installed connectors with no key; never a guess
            raise LookupError(f"{row.connector} cannot be read here without a key")
        return PublicStatusProbe(public_hosts(plan.spec, row), resolver=resolver, transport=transport)

    return client_for


def probe_opener(found: Connectables, transport: httpx.AsyncBaseTransport | None) -> ProbeOpener:
    """Opens a probe client for one plan and key: its one host, its declared routes, the key in a header."""

    def opener(plan: ConnectPlan, key: SecretStr, routes: tuple[str, ...]) -> ProbeClient:
        return ProbeClient(
            plan.host,
            routes=routes,
            secret_headers=plan.key_headers(key),
            headers=found.headers.get(plan.connector),
            transport=transport,
        )

    return opener


def reader_client(found: Connectables, transport: httpx.AsyncBaseTransport | None) -> ClientFor:
    """The core's read-only client for one connector's reads: its one host, the key in its secret headers."""

    def client_for(connector: str, key: SecretStr) -> contextlib.AbstractAsyncContextManager[JsonReader]:
        plan = found.plans.get(connector)
        if plan is None:  # the manager reads only installed connectors; never a guess
            raise LookupError(f"{connector} cannot be read here")
        return JsonClient(
            f"https://{plan.host}",
            policy=NetPolicy(allowed_hosts=frozenset({plan.host})),
            headers=found.headers.get(connector),
            secret_headers=plan.key_headers(key),
            transport=transport,
        )

    return client_for


def settings_of(row: ConnectionRow) -> dict[str, SettingValue]:
    """A connection's stored settings as a probe takes them (text, or a tuple of texts)."""
    out: dict[str, SettingValue] = {}
    for name, value in row.settings.items():
        if isinstance(value, str):
            out[name] = value
        elif isinstance(value, list | tuple) and all(isinstance(item, str) for item in value):
            out[name] = tuple(value)
    return out


# ---- the keys the flags name, and which are in the vault already ---------------------------------------


@dataclass(frozen=True)
class FlagKey:
    """A key a dashboard flag names: where its card is, its settings, and the variable it is kept in."""

    project: str
    connector: str
    env: str
    settings: Mapping[str, SettingValue] = field(default_factory=dict)

    @property
    def id(self) -> str:
        """``slug/connector``."""
        return f"{self.project}/{self.connector}"


class SupabaseEntry(Protocol):
    """One line of the Supabase list (``tools.dashboard_supabase.SupabaseProject``)."""

    @property
    def ref(self) -> str:
        """The project's ref."""
        ...

    @property
    def token_env(self) -> str:
        """The variable its token is kept in."""
        ...

    @property
    def unused(self) -> Sequence[str]:
        """Services it switched off on purpose."""
        ...


def flag_keys(
    *,
    paddle_env: str | None,
    github_env: str | None,
    repos: Mapping[str, str],
    backends: Mapping[str, SupabaseEntry],
    stripe_env: str | None = None,
) -> list[FlagKey]:
    """Every key the flags name, with the settings a connection would need."""
    keys: list[FlagKey] = []
    if paddle_env:
        keys.append(FlagKey(PADDLE_PROJECT, "paddle", paddle_env))
    if stripe_env:
        keys.append(FlagKey(STRIPE_PROJECT, "stripe", stripe_env))
    if github_env:
        keys += [FlagKey(project, "github", github_env, {"repo": repo}) for project, repo in repos.items()]
    for project, entry in backends.items():
        settings: dict[str, SettingValue] = {"ref": entry.ref}
        if entry.unused:
            settings["unused"] = tuple(entry.unused)
        keys.append(FlagKey(project, "supabase", entry.token_env, settings))
    return keys


async def held_keys(db: Database, tenant: UUID) -> Held:
    """Each (project slug, connector) whose key is in the vault now (a working connection)."""
    held: set[tuple[str, str]] = set()
    for workspace in await WorkspaceRows(db.scoped(tenant)).workspaces():
        rows = await Connections(db.scoped(tenant, workspace.workspace_id)).list_for_workspace()
        held.update((workspace.slug, row.connector) for row in rows if row.status in WORKING)
    return frozenset(held)


def connection_statuses(database: Callable[[], Awaitable[Database]], tenant: UUID) -> Statuses:
    """How each connection of one workspace stands now, for that workspace's own agents (``revenue.read``)."""

    async def statuses(workspace: WorkspaceRow) -> dict[str, str]:
        scope = (await database()).scoped(tenant, workspace.workspace_id)
        return {row.connector: row.status for row in await Connections(scope).list_for_workspace()}

    return statuses


def in_vault(url: SecretStr | None, tenant: UUID) -> Vaulted:
    """At start, before the app runs: which flags' keys are in the vault already (none without a database)."""
    if url is None:
        return Vaulted()

    async def read() -> Held:
        db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
        try:
            return await held_keys(db, tenant)
        finally:
            await db.close()

    try:
        return Vaulted(asyncio.run(read()))
    except StoreError as exc:
        print(f"dashboard: could not see which keys are in the vault ({exc.code.value}); the flags are used.")
        return Vaulted()


@dataclass(frozen=True)
class Vaulted:
    """The flags' keys already in the vault: their cards come from the connection, so the flag is ignored."""

    held: Held = frozenset()

    def paddle(self, key_env: str | None) -> bool:
        """Whether ``--paddle-key-env`` should still be read."""
        if not key_env or (PADDLE_PROJECT, "paddle") not in self.held:
            return bool(key_env)
        print(f"dashboard: --paddle-key-env {key_env}: Paddle for {PADDLE_PROJECT} is already in the vault,")
        print("dashboard: ignored (its Revenue and Clients cards are read with the key in the vault).")
        return False

    def stripe(self, key_env: str | None) -> bool:
        """Whether ``--stripe-key-env`` should still be read (not once its Stripe is in the vault)."""
        if not key_env or (STRIPE_PROJECT, "stripe") not in self.held:
            return bool(key_env)
        print(f"dashboard: --stripe-key-env {key_env}: Stripe for {STRIPE_PROJECT} is already in the vault,")
        print("dashboard: ignored (its Stripe card is read with the key in the vault).")
        return False

    def repos(self, repos: Mapping[str, str], token_env: str | None) -> dict[str, str]:
        """The repositories ``--github-token-env`` should still read for their Code cards."""
        kept = {project: repo for project, repo in repos.items() if (project, "github") not in self.held}
        gone = sorted(set(repos) - set(kept))
        if token_env and gone:
            print(
                f"dashboard: --github-token-env {token_env}: GitHub for {', '.join(gone)} is already in the "
                "vault, ignored for those Code cards (the token still adds projects and serves the chat)."
            )
        return kept

    def backends[T](self, backends: Mapping[str, T]) -> dict[str, T]:
        """The Supabase list's projects whose token should still be read."""
        kept = {
            project: entry for project, entry in backends.items() if (project, "supabase") not in self.held
        }
        for project in sorted(set(backends) - set(kept)):
            print(f"dashboard: --supabase: Supabase for {project} is already in the vault, ignored.")
        return kept


# ---- the import banner ---------------------------------------------------------------------------------


def usable_key(raw: str) -> bool:
    """A key with no spaces or control characters (as ``tools.dashboard_sources.usable_secret``)."""
    return bool(raw) and raw.isascii() and raw.isprintable() and " " not in raw


class ServerSavedKeys:
    """The keys this server already holds that a project may be connected with (``SavedKeys``).

    ``names`` maps a connector to the environment variable its key was filled in under at start
    (``--healthchecks-key-env``: the Healthchecks read key the Monitoring agent reads, from a server
    credential or the vault): the same key for every project. Read here, by the server process, each
    time; never sent anywhere else. ``github`` finds the key for one project's own repository.
    """

    def __init__(
        self, env: Mapping[str, str], names: Mapping[str, str | None], github: SavedGitHub | None = None
    ) -> None:
        self._env = env
        self._names = {connector: name for connector, name in names.items() if name}
        self._github = github

    async def saved(
        self, connector: str, workspace: WorkspaceRow, settings: Mapping[str, str | Sequence[str]] | None
    ) -> SavedKey | None:
        """The key saved for ``connector`` (for ``workspace``), if one is there and could be a key."""
        if connector == GITHUB:
            return None if self._github is None else await self._github.saved(workspace, settings)
        name = self._names.get(connector)
        raw = self._env.get(name, "").strip() if name is not None else ""
        return SavedKey(SecretStr(raw)) if usable_key(raw) else None


class LaptopImport:
    """The banner's keys and the import: the server process reads each variable itself (``KeyImports``)."""

    def __init__(  # noqa: PLR0913  # the keys, where they are, what they may be, and the vault's side
        self,
        keys: Sequence[FlagKey],
        env: Mapping[str, str],
        catalogue: Mapping[str, ConnectSpec],
        directory: WorkspaceDirectory,
        *,
        held: Callable[[], Awaitable[Held]],
        importer: Callable[[], Awaitable[KeyImport]],
        changed: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._keys = [key for key in keys if key.connector in catalogue]
        self._env = env
        self._catalogue = catalogue
        self._directory = directory
        self._held = held
        self._importer = importer
        self._changed = changed

    def __bool__(self) -> bool:
        return bool(self._keys)

    async def offers(self) -> list[ImportOffer]:
        """Each key the flags name, and how it stands; the variables are read for their shape only."""
        held = await self._held()
        return [
            ImportOffer(key.project, key.connector, key.env, self._state(key, held)) for key in self._keys
        ]

    async def options(self, attested: frozenset[str]) -> dict[str, object]:
        """Windows Hello options for exactly the ready keys."""
        items = await self._items(attested)
        return await (await self._importer()).options(items)

    async def run(
        self, attested: frozenset[str], credential: dict[str, object] | None, now: datetime
    ) -> list[ImportLine] | ConnectVerdict:
        """Import the ready keys once Windows Hello signed exactly that list."""
        items = await self._items(attested)
        done = await (await self._importer()).signed(items, credential, principal=acting(), now=now)
        if not isinstance(done, ConnectVerdict) and any(line.imported for line in done) and self._changed:
            await self._changed()
        return done

    def _state(self, key: FlagKey, held: Held) -> OfferState:
        if (key.project, key.connector) in held:
            return "in_vault"
        raw = self._env.get(key.env, "").strip()
        if not raw:
            return "not_set"
        if not usable_key(raw) or not self._catalogue[key.connector].key_matches(raw):
            return "not_usable"
        return "ready"

    async def _items(self, attested: frozenset[str]) -> list[ImportItem]:
        held = await self._held()
        items = []
        for key in self._keys:
            workspace = self._directory.find(key.project)
            if workspace is None or self._state(key, held) != "ready":
                continue
            spec = self._catalogue[key.connector]
            items.append(
                ImportItem(
                    workspace=workspace,
                    connector=key.connector,
                    settings=dict(key.settings),
                    source=key.env,
                    key=SecretStr(self._env[key.env].strip()),
                    attested=spec.needs_attestation and key.id in attested,
                )
            )
        return items


# ---- the wiring -----------------------------------------------------------------------------------------


class KeyedLedger(StoreLedger):
    """The manager's ledger, limited to the connectors it reads with a key or none (never a sign-in one).

    A mailbox connected by signing in (ADR-045) is read by the mailbox reader (``tools.dashboard_email``);
    left in, the manager would say every minute that it is not installed.
    """

    def __init__(self, scope: Scoped, connectors: frozenset[str]) -> None:
        super().__init__(scope)
        self._connectors = connectors

    async def live(self) -> Sequence[ConnectionRow]:
        """Every live connection of a connector this manager reads."""
        return [row for row in await super().live() if row.connector in self._connectors]


class Laptop(StepUp, Protocol):
    """What the wiring needs of the laptop's switches: the database and Windows Hello (``LaptopSwitches``)."""

    async def database(self) -> Database:
        """The laptop database's pool."""
        ...


class _Later:
    """One project's control, made once the database is open (the first request opens it).

    After a change that took (connect, new key, disconnect, remove) ``changed`` is awaited,
    so the reader starts or stops at once instead of at its next minute.
    """

    def __init__(
        self, made: Callable[[], Awaitable[ProjectConnections]], changed: Callable[[], Awaitable[None]]
    ) -> None:
        self._made = made
        self._changed = changed

    async def _after(self, outcome: ConnectOutcome) -> ConnectOutcome:
        if outcome.verdict is ConnectVerdict.DONE:
            await self._changed()
        return outcome

    async def connections(self) -> list[ConnectionRow]:
        return await (await self._made()).connections()

    async def key_ends(self, rows: Sequence[ConnectionRow]) -> dict[str, datetime | None]:
        return await (await self._made()).key_ends(rows)

    async def connect_options(
        self,
        connector: str,
        settings: Mapping[str, str | Sequence[str]],
        key: SecretStr,
        *,
        attested: bool = False,
        saved: bool = False,
    ) -> dict[str, object]:
        return await (await self._made()).connect_options(
            connector, settings, key, attested=attested, saved=saved
        )

    async def rotate_options(
        self,
        connector: str,
        key: SecretStr,
        settings: Mapping[str, str | Sequence[str]] | None = None,
        *,
        attested: bool = False,
    ) -> dict[str, object]:
        return await (await self._made()).rotate_options(connector, key, settings, attested=attested)

    async def connect(  # noqa: PLR0913  # as ConnectorControl.connect
        self,
        connector: str,
        settings: Mapping[str, str | Sequence[str]],
        key: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        expires_at: datetime | None = None,
        attested: bool = False,
        saved: bool = False,
    ) -> ConnectOutcome:
        control = await self._made()
        return await self._after(await control.connect(
            connector, settings, key, credential, principal=principal, channel=channel, now=now,
            expires_at=expires_at, attested=attested, saved=saved,
        ))  # fmt: skip

    async def rotate(  # noqa: PLR0913  # as ConnectorControl.rotate
        self,
        connector: str,
        key: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        settings: Mapping[str, str | Sequence[str]] | None = None,
        expires_at: datetime | None = None,
        attested: bool = False,
    ) -> ConnectOutcome:
        control = await self._made()
        return await self._after(await control.rotate(
            connector, key, credential, principal=principal, channel=channel, now=now, settings=settings,
            expires_at=expires_at, attested=attested,
        ))  # fmt: skip

    async def disconnect(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> ConnectOutcome:
        control = await self._made()
        return await self._after(
            await control.disconnect(connector, principal=principal, channel=channel, now=now)
        )

    async def remove(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> ConnectOutcome:
        control = await self._made()
        return await self._after(
            await control.remove(connector, principal=principal, channel=channel, now=now)
        )


class ConnectionsWiring:
    """Connect, the live board, the reader and the import banner, for a dashboard run with ``--switches``."""

    def __init__(  # noqa: PLR0913  # what can be connected, where, the vault and the outside world
        self,
        found: Connectables,
        laptop: Laptop,
        tenant: UUID,
        directory: WorkspaceDirectory,
        *,
        keyring: Keyring | None,
        clock: Clock,
        transport: httpx.AsyncBaseTransport | None = None,
        topic: SecretStr | None = None,
        demo: bool = False,
        keys: Sequence[FlagKey] = (),
        env: Mapping[str, str] | None = None,
        resolver: Resolver = resolve,
        email: EmailWiring | None = None,
        sleep: Sleep = asyncio.sleep,
        saved_keys: ServerSavedKeys | None = None,
    ) -> None:
        self._sleep = sleep  # the waits between tries at the database
        self._saved_keys = saved_keys
        self.found = found
        self.email = email if email else None
        self._resolver = resolver
        self._laptop = laptop
        self._tenant = tenant
        self._directory = directory
        self._keyring = keyring
        self._clock = clock
        self._transport = transport
        self._topic = topic
        self._demo = demo
        self._sealer = KeySealer(keyring) if keyring is not None else None
        self._opener = probe_opener(found, transport)
        self._board: LivePortfolio | None = None
        self._manager: ConnectorManager | None = None
        self._task: asyncio.Task[None] | None = None
        self._listeners: list[Callable[[], None]] = []
        self._log = get_logger("agentzaaheen.dashboard")
        imports = LaptopImport(
            keys,
            env or {},
            found.catalogue,
            directory,
            held=self._held,
            importer=self._key_import,
            changed=self.changed,
        )
        self.importer = imports if imports else None

    # ---- the parts the app is built with

    def board(self, base: Portfolio) -> LivePortfolio:
        """The live board laid over ``base`` (today's portfolio, the flags' live cards included)."""
        offers = [
            Offer.from_spec(connector, plan.spec) for connector, plan in sorted(self.found.plans.items())
        ]
        self._board = LivePortfolio(
            base,
            offers=offers,
            names=lambda: {w.slug: w.name for w in self._directory.all()},
            demo=self._demo,
            clock=self._clock,
        )
        return self._board

    def desk(self) -> ConnectionsDesk:
        """The Connectors tab's Connect, with the import banner when the flags name keys."""
        return ConnectionsDesk(
            self.found.catalogue,
            self._control_for,
            self._clock,
            importer=self.importer,
            oauth=None if self.email is None else self.email.desk(),
            about=self.found.about,
            saved_keys=self._saved_keys,
            assignments=AssignmentsDesk(
                self._unowned,
                self._assignment_control,
                {connector: plan.spec.display_name for connector, plan in self.found.plans.items()},
            ),
        )

    # ---- a shared account's items with no project, and the owner's "Belongs to"

    async def _unowned(self) -> UnownedItems:
        return UnownedItems(checked=False) if self._manager is None else await self._manager.unowned()

    def _known(self, connector: str) -> frozenset[str]:
        items = () if self._manager is None else self._manager.items_of(connector)
        return frozenset(item.key for item in items)

    async def _read_again(self, connector: str) -> None:
        if self._manager is None:
            return
        try:
            await self._manager.read_again(connector)
        except Exception as exc:  # noqa: BLE001  # the choice was saved; the next scheduled read shows it
            say(
                self._log,
                "connector_manager_failed",
                stage="read again after a choice",
                kind=type(exc).__name__,
            )

    async def _assignment_control(self) -> AssignmentControl:
        return AssignmentControl(
            await self._laptop.database(),
            self._tenant,
            passkeys=self._laptop,
            clock=self._clock,
            known=self._known,
            on_change=self._read_again,
        )

    # ---- started and stopped with the app

    async def start(self) -> None:
        """Start reading every live connection (needs the vault's master key to open their keys)."""
        if self.email is not None:
            await self.email.start()
        if self._board is None or not self.found.plans:
            return
        if self._keyring is None:
            print("dashboard: no vault master key, so connected services are not read.")
            return
        self._task = asyncio.create_task(self._read(self._board), name="connector-manager")
        names = ", ".join(plan.spec.display_name for _, plan in sorted(self.found.plans.items()))
        print(f"dashboard: services connected on the Customize page ({names}) are read from the vault.")

    async def _read(self, board: LivePortfolio) -> None:
        """Wait for the database (tried again until it answers), then read until stopped."""

        async def made() -> ConnectorManager:
            return self._made_manager(await self._laptop.database(), board)

        self._manager = await when_ready("connector reader", made, sleep=self._sleep)
        await self._manager.run()

    def _made_manager(self, db: Database, board: LivePortfolio) -> ConnectorManager:
        """The connector reader over the open database."""
        return ConnectorManager(
            KeyedLedger(db.scoped(self._tenant), frozenset(self.found.plans)),
            {c: Plug.from_spec(plan.connectable, plan.spec) for c, plan in self.found.plans.items()},
            board,
            open_key=self._open_key,
            client_for=reader_client(self.found, self._transport),
            recheck=self._recheck,
            now_writes=self._now_writes,
            clock=self._clock,
            keyless_client=keyless_client(self.found, self._transport, self._resolver),
        )

    async def close(self) -> None:
        """Stop every reader."""
        if self.email is not None:
            await self.email.close()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._manager is not None:
            await self._manager.close()

    def on_change(self, listener: Callable[[], None]) -> None:
        """Call ``listener`` whenever a connection changes (product documents read again at once, G25)."""
        self._listeners.append(listener)

    async def changed(self) -> None:
        """A connection changed: tell the listeners, then start or stop its reader now.

        A reader failure waits for the next minute.
        """
        for listener in self._listeners:
            listener()
        if self._manager is None:
            return
        try:
            await self._manager.reconcile()
        except Exception as exc:  # noqa: BLE001  # the change itself was saved; the minute's check retries
            say(self._log, "connector_manager_failed", stage="check the connections", kind=type(exc).__name__)

    # ---- inside

    def _control_for(self, workspace: WorkspaceRow, limiter: AttemptLimiter) -> ProjectConnections:
        async def made() -> ProjectConnections:
            return self._make(await self._laptop.database(), workspace, limiter)

        return _Later(made, self.changed)

    def _make(self, db: Database, workspace: WorkspaceRow, limiter: AttemptLimiter) -> ConnectorControl:
        make = control_maker(
            db,
            self._tenant,
            plans=self.found.plans,
            opener=self._opener,
            sealer=self._sealer,
            passkeys=self._laptop,
        )
        made = make(workspace, limiter)
        assert isinstance(made, ConnectorControl)  # noqa: S101  # control_maker makes nothing else
        return made

    async def _held(self) -> Held:
        return await held_keys(await self._laptop.database(), self._tenant)

    async def _key_import(self) -> KeyImport:
        db = await self._laptop.database()
        limiter = AttemptLimiter()  # an import is bounded by its signed list, not by the connect limit
        return KeyImport(lambda workspace: self._make(db, workspace, limiter), passkeys=self._laptop)

    async def open_key(self, row: ConnectionRow) -> SecretStr:
        """A connection's read-only key, opened from the vault for one use (the customer-name check, G24)."""
        return await self._open_key(row)

    async def _open_key(self, row: ConnectionRow) -> SecretStr:
        if self._keyring is None:  # the reader starts only with a keyring; the name check may ask without
            raise LookupError("no vault master key")
        db = await self._laptop.database()
        slot = CredentialSlot(
            tenant_id=self._tenant,
            project_id=row.project_id,
            connector=row.connector,
            name=KEY_NAME,
            environment=ENVIRONMENT,
        )
        return await open_credential(db.scoped(self._tenant, row.project_id), self._keyring, slot)

    async def _recheck(self, row: ConnectionRow, key: SecretStr) -> ProbeResult:
        plan = self.found.plans.get(row.connector)
        if plan is None:
            return probe_failed(ProbeKind.WRITE, "connect.not_installed")
        return await recheck_probe(plan, settings_of(row), key, self._opener)

    async def _now_writes(self, row: ConnectionRow) -> None:
        if self._topic is None:
            return
        workspace = self._directory.by_id(row.project_id)
        plan = self.found.plans.get(row.connector)
        service = row.connector if plan is None else plan.spec.display_name
        project = row.connector if workspace is None else workspace.name
        async with PushClient(self._topic, transport=self._transport) as push:
            await push.send(
                f"{service} key can now change things",
                f"The {service} key for {project} can now change things, so it is no longer read. Make a new "
                "read-only key and connect it again on the Customize page.",
                priority="high",
            )


def connections_for(  # noqa: PLR0913  # the options, what exists, the laptop, and the outside world
    ns: argparse.Namespace,
    env: Mapping[str, str],
    registry: Registry,
    *,
    plugins_root: Path,
    laptop: Laptop | None,
    directory: WorkspaceDirectory,
    tenant: UUID,
    off: frozenset[str],
    keyring: Keyring | None,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
    repos: Mapping[str, str],
    backends: Mapping[str, SupabaseEntry],
    classifier: Classifier | None = None,
    sender_names: SenderNames | None = None,
    names: Callable[[], Awaitable[NameSource | None]] | None = None,
    no_names: NoNamesConfirmed | None = None,
    github: SavedGitHub | None = None,
) -> ConnectionsWiring | None:
    """The wiring for this run: only with ``--switches`` (the laptop database); otherwise ``None``.

    ``classifier`` sorts new emails with the chat's model; it asks ``data_allowed`` for each email (ADR-046
    slice 4, ``GatedClassifier``), and with none emails are sorted by code rules alone (ADR-045 E3).
    ``sender_names`` takes the names email senders gave, for the customer-name check (G24); ``no_names`` is
    the owner's word that there are no customer names (without it an empty list holds every reply).
    ``github`` finds the GitHub key already here that covers a new project's repository (S1a).
    """
    if laptop is None:
        return None
    topic = ntfy_topic(env, ns.ntfy_topic_env) if ns.ntfy_topic_env else None
    found = connect_plans(registry, plugins_root, off=off)
    keys = flag_keys(
        paddle_env=ns.paddle_key_env,
        github_env=ns.github_token_env,
        repos=repos,
        backends=backends,
        stripe_env=getattr(ns, "stripe_key_env", None),
    )
    email = EmailWiring(
        oauth_specs(registry, plugins_root, off=off),
        laptop.database,
        laptop,
        tenant,
        keyring=keyring,
        clock=clock,
        transport=transport,
        classifier=classifier,
        topic=topic,
        sender_names=sender_names,
        names=names,  # the send's leak check reads the customer names fresh (ADR-SEC-002)
        no_names=no_names,
    )
    return ConnectionsWiring(
        found,
        laptop,
        tenant,
        directory,
        keyring=keyring,
        clock=clock,
        transport=transport,
        topic=topic,
        demo=ns.demo,
        keys=keys,
        env=env,
        email=email,
        # The Healthchecks read key Monitoring reads, filled in at start (a credential, or the vault).
        saved_keys=ServerSavedKeys(env, {"healthchecks": getattr(ns, "healthchecks_key_env", None)}, github),
    )


def joined_start(
    first: Callable[[], Awaitable[None]] | None, wiring: ConnectionsWiring | None
) -> Callable[[], Awaitable[None]] | None:
    """The app's start: the dashboard's jobs, then the connected services' reader."""
    if wiring is None:
        return first

    async def start() -> None:
        if first is not None:
            await first()
        await wiring.start()

    return start


def joined_close(
    wiring: ConnectionsWiring | None, last: Callable[[], Awaitable[None]] | None
) -> Callable[[], Awaitable[None]] | None:
    """The app's close: the reader first (it uses the database), then the dashboard's jobs and database."""
    if wiring is None:
        return last

    async def close() -> None:
        await wiring.close()
        if last is not None:
            await last()

    return close
