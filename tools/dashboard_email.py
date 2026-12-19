"""Mailboxes connected from the dashboard, wired into it (ADR-045 slices E1-E2). Only with ``--switches``.

``tools.dashboard_connections`` calls in here so a customer can connect their own
Gmail or Outlook to a project from the Connectors tab, signing in with their own OAuth app:

- **The plans.** Each connector whose ``plugin.yaml`` says ``key_format: oauth``
  becomes an :class:`~agentzaaheen.core.policy.email_connect.OAuthPlan` with its
  provider's fixed sign-in and token calls and read probe: Google's
  (:class:`~agentzaaheen.core.net.google.GoogleOAuth`,
  :class:`~agentzaaheen.core.net.gmail.GmailClient`) or Microsoft's
  (:class:`~agentzaaheen.core.net.microsoft.MicrosoftOAuth` for the customer's own
  directory, :class:`~agentzaaheen.core.net.outlook.OutlookClient`), each through
  pinned public https to its provider's fixed hosts only. No plugin code runs.
- **Connect.** :class:`~agentzaaheen.core.api.email_connect.OAuthDesk` over one
  :class:`~agentzaaheen.core.policy.email_connect.OAuthControl` per project, sharing
  one set of sign-ins in flight (10 minutes, single use) and the Connect flow's limiter.
- **The reader.** A :class:`~agentzaaheen.core.runner.email_poll.MailPoller` started
  with the app and stopped with it: every five minutes, each live mailbox's tokens are
  opened from the vault for that round only. It starts with no mailbox connected (each round
  lists the live ones), and a database that does not answer at start is tried again until it does.
- **Triage (E3).** After each poll, :class:`~agentzaaheen.core.runner.email_triage.TriageJob`
  puts the new emails on the escalation ladder: code rules, and the chat's model only while
  ``data_allowed`` says it may have customer data, asked for each email (the caller hands in a
  gated classifier or nothing: then rules only, fail closed). A severe (L4) email is told to the owner's
  phone through ntfy with no content. The briefing's inbox line reads the counts here.
- **Re-triage (0056).** The same round hands its spare time to
  :class:`~agentzaaheen.core.runner.email_retriage.RetriageJob`: another look, with the same gated model,
  at the emails someone asked about (:class:`LaptopEmailRetriage`, the Email triage panel), a few per poll,
  only raising a class. Like the reader, it never runs while the copy is in standby.
- **Approve and send (E5, ADR-SEC-002).** Each mailbox connector's
  :class:`~agentzaaheen.core.policy.email_send.SendPlan` (its provider's token calls, the thread check and
  the one send: :class:`~agentzaaheen.core.net.gmail.GmailSender` or
  :class:`~agentzaaheen.core.net.outlook.OutlookSender`) behind one
  :class:`~agentzaaheen.core.policy.email_send.EmailSending`, which the drafts page calls when a person
  approves a draft with their passkey, and which the reader calls after each poll to settle sends that may
  have gone out and to check each sender daily. The leak check reads the customer names fresh each time;
  with no name list, nothing is sent.
- **The morning email report.** :meth:`EmailWiring.morning_report` is handed to the daily summaries: each
  morning it writes each workspace's report on that workspace's own board, by code
  (:class:`~agentzaaheen.core.api.email_morning.EmailReporting`), and returns it in counts for the briefing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.email_connect import OAuthDesk, ProjectOAuth
from agentzaaheen.core.api.email_morning import EmailReporting
from agentzaaheen.core.api.email_sends import EmailSendPages
from agentzaaheen.core.api.email_shared import SharedMailboxesApi
from agentzaaheen.core.api.summary import InboxFact, inbox_fact
from agentzaaheen.core.broker import BrokerError, KeySealer, open_credential
from agentzaaheen.core.llm_gateway import NameSource
from agentzaaheen.core.net.gmail import GmailClient, GmailSender
from agentzaaheen.core.net.google import GoogleHttp, GoogleOAuth
from agentzaaheen.core.net.microsoft import MicrosoftHttp, MicrosoftOAuth
from agentzaaheen.core.net.outlook import OutlookClient, OutlookSender
from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.net.push import PushClient
from agentzaaheen.core.policy import AttemptLimiter, Channel, Ledger, Principal
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.email_connect import (
    MailStatus,
    OAuthControl,
    OAuthOutcome,
    OAuthPlan,
    OAuthStates,
)
from agentzaaheen.core.policy.email_drafts import EMAIL_THREAD
from agentzaaheen.core.policy.email_retriage import RetriageAsk, RetriageControl, RetriageView
from agentzaaheen.core.policy.email_send import EmailSending, SendOutcome, SendPlan, SendsPage
from agentzaaheen.core.policy.email_shared import SharedMailboxes, SharedOutcome, SharedPage
from agentzaaheen.core.policy.reply_names import NoNamesConfirmed, ReplyNames, reply_names
from agentzaaheen.core.registry import Registry
from agentzaaheen.core.registry.connectors import ConnectSpec, read_connect
from agentzaaheen.core.registry.files import ItemError
from agentzaaheen.core.runner.email_poll import MailPoller, Reader, SenderNames, StoreMail
from agentzaaheen.core.runner.email_retriage import RetriageJob, StoreRetriage
from agentzaaheen.core.runner.email_triage import Classifier, TriageJob
from agentzaaheen.core.store import ConnectionRow, Database, Records, SlotKey, WorkspaceRow
from agentzaaheen.core.store.email_triage import EmailTriageRows
from agentzaaheen.core.vault import CredentialSlot, Keyring, VaultError
from tools.dashboard_retry import Sleep, when_ready

Clock = Callable[[], datetime]


def oauth_specs(
    registry: Registry, plugins_root: Path, *, off: frozenset[str] = frozenset()
) -> dict[str, ConnectSpec]:
    """Each connector connected by signing in (``key_format: oauth``), by id; switched-off ones left out."""
    specs: dict[str, ConnectSpec] = {}
    for connector in registry.connectors:
        folder = plugins_root / "connectors" / connector.id
        try:
            spec = read_connect(folder) if folder.is_dir() else None
        except ItemError:  # the registry said why when it loaded
            continue
        if spec is None or spec.oauth is None or connector.id in off:
            continue
        specs[connector.id] = spec
    return specs


def provider_plans(
    specs: Mapping[str, ConnectSpec],
    *,
    resolver: Resolver = resolve,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[dict[str, OAuthPlan], dict[str, Reader]]:
    """Each sign-in connector's connect plan and reader, with its provider's fixed calls (Gmail, or Outlook).

    Google's and Microsoft's calls each go through their own pinned client to their own fixed hosts only.
    """
    google_http = GoogleHttp(resolver=resolver, transport=transport)
    google, gmail = GoogleOAuth(google_http), GmailClient(google_http)
    microsoft_http = MicrosoftHttp(resolver=resolver, transport=transport)
    microsoft, outlook = MicrosoftOAuth(microsoft_http), OutlookClient(microsoft_http)

    def directory(tenant: str) -> MicrosoftOAuth:  # the calls for one customer's directory, checked again
        return MicrosoftOAuth(microsoft_http, tenant)

    plans: dict[str, OAuthPlan] = {}
    readers: dict[str, Reader] = {}
    for connector, spec in specs.items():
        if spec.oauth is None:
            continue
        scopes = spec.oauth.scopes
        if spec.oauth.provider == "microsoft":
            plans[connector] = OAuthPlan(connector, spec, microsoft, outlook, tenants=directory)
            readers[connector] = Reader(
                connector, scopes, microsoft, outlook, kind="microsoft", tenants=directory,
                shared_scopes=spec.oauth.shared,
            )  # fmt: skip
        else:
            plans[connector] = OAuthPlan(connector, spec, google, gmail)
            readers[connector] = Reader(connector, scopes, google, gmail)
    return plans, readers


def send_plans(
    specs: Mapping[str, ConnectSpec],
    *,
    resolver: Resolver = resolve,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, SendPlan]:
    """Each sign-in connector's sending tools (ADR-SEC-002): its provider's token calls, thread check, send.

    Through the same pinned clients to each provider's fixed hosts only; nothing here sends by itself.
    """
    google_http = GoogleHttp(resolver=resolver, transport=transport)
    microsoft_http = MicrosoftHttp(resolver=resolver, transport=transport)

    def directory(tenant: str) -> MicrosoftOAuth:
        return MicrosoftOAuth(microsoft_http, tenant)

    plans: dict[str, SendPlan] = {}
    for connector, spec in specs.items():
        if spec.oauth is None:
            continue
        if spec.oauth.provider == "microsoft":
            plans[connector] = SendPlan(
                connector, "microsoft", spec.oauth.scopes, MicrosoftOAuth(microsoft_http),
                OutlookClient(microsoft_http), OutlookSender(microsoft_http), tenants=directory,
                shared_scopes=spec.oauth.shared,
            )  # fmt: skip
        else:
            plans[connector] = SendPlan(
                connector, "google", spec.oauth.scopes, GoogleOAuth(google_http), GmailClient(google_http),
                GmailSender(google_http),
            )  # fmt: skip
    return plans


class _LaterSends:
    """The drafts page's sends, made once the database is open (the first request opens it)."""

    def __init__(self, made: Callable[[], Awaitable[EmailSending]]) -> None:
        self._made = made

    async def page(self, workspace_id: UUID, principal: Principal) -> SendsPage:
        return await (await self._made()).page(workspace_id, principal)

    async def options(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> dict[str, object]:
        return await (await self._made()).options(workspace_id, action_id, principal)

    async def send(
        self,
        workspace_id: UUID,
        action_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SendOutcome:
        return await (await self._made()).send(workspace_id, action_id, credential, principal=principal)


class _Later:
    """One project's sign-in control, made once the database is open (the first request opens it)."""

    def __init__(self, workspace: WorkspaceRow, made: Callable[[], Awaitable[OAuthControl]]) -> None:
        self._workspace = workspace
        self._made = made

    async def _control(self) -> OAuthControl:
        return await self._made()

    @property
    def workspace_id(self) -> UUID:
        return self._workspace.workspace_id

    async def mail_status(self, rows: Sequence[ConnectionRow], since: datetime) -> dict[str, MailStatus]:
        return await (await self._control()).mail_status(rows, since)

    async def start_options(
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        *,
        tenant: str | None = None,
        shared: bool = False,
    ) -> dict[str, object]:
        return await (await self._control()).start_options(
            connector, client_id, client_secret, tenant=tenant, shared=shared
        )

    async def start(  # noqa: PLR0913  # as OAuthControl.start
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        redirect_uri: str,
        binding: str,
        tenant: str | None = None,
        shared: bool = False,
    ) -> OAuthOutcome:
        control = await self._control()
        return await control.start(
            connector, client_id, client_secret, credential, principal=principal, channel=channel, now=now,
            redirect_uri=redirect_uri, binding=binding, tenant=tenant, shared=shared,
        )  # fmt: skip

    async def finish(  # noqa: PLR0913  # as OAuthControl.finish
        self,
        state: str,
        code: SecretStr | None,
        error: str | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        binding: str,
        reason: str | None = None,
    ) -> OAuthOutcome:
        control = await self._control()
        return await control.finish(state, code, error, principal=principal, channel=channel, now=now,
                                    binding=binding, reason=reason)  # fmt: skip

    async def disconnect(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> OAuthOutcome:
        return await (await self._control()).disconnect(
            connector, principal=principal, channel=channel, now=now
        )

    async def remove(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> OAuthOutcome:
        return await (await self._control()).remove(connector, principal=principal, channel=channel, now=now)

    async def sender_options(
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        *,
        tenant: str | None = None,
        shared: bool = False,
    ) -> dict[str, object]:
        control = await self._control()
        return await control.sender_options(connector, client_id, client_secret, tenant=tenant, shared=shared)

    async def start_sender(  # noqa: PLR0913  # as OAuthControl.start_sender
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        redirect_uri: str,
        binding: str,
        tenant: str | None = None,
        shared: bool = False,
    ) -> OAuthOutcome:
        control = await self._control()
        return await control.start_sender(
            connector, client_id, client_secret, credential, principal=principal, channel=channel, now=now,
            redirect_uri=redirect_uri, binding=binding, tenant=tenant, shared=shared,
        )  # fmt: skip

    async def disconnect_sender(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> OAuthOutcome:
        return await (await self._control()).disconnect_sender(
            connector, principal=principal, channel=channel, now=now
        )


class _LaterShared:
    """The Email tab's shared mailboxes (ADR-SEC-020), made once the database is open."""

    def __init__(self, made: Callable[[], Awaitable[SharedMailboxes]]) -> None:
        self._made = made

    async def page(self, workspace_id: UUID, principal: Principal) -> SharedPage:
        return await (await self._made()).page(workspace_id, principal)

    async def options(
        self,
        workspace_id: UUID,
        connector: str,
        address: str,
        change: Literal["add", "remove"],
        principal: Principal,
    ) -> dict[str, object]:
        return await (await self._made()).options(workspace_id, connector, address, change, principal)

    async def add(
        self,
        workspace_id: UUID,
        connector: str,
        address: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SharedOutcome:
        return await (await self._made()).add(
            workspace_id, connector, address, credential, principal=principal
        )

    async def remove(
        self,
        workspace_id: UUID,
        connector: str,
        address: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SharedOutcome:
        return await (await self._made()).remove(
            workspace_id, connector, address, credential, principal=principal
        )


class EmailWiring:
    """Connect a mailbox and read it, for a dashboard run with ``--switches``."""

    def __init__(  # noqa: PLR0913  # what can be connected, where, the vault and the outside world
        self,
        specs: Mapping[str, ConnectSpec],
        database: Callable[[], Awaitable[Database]],
        passkeys: StepUp,
        tenant: UUID,
        *,
        keyring: Keyring | None,
        clock: Clock,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver = resolve,
        classifier: Classifier | None = None,
        topic: SecretStr | None = None,
        sender_names: SenderNames | None = None,
        names: Callable[[], Awaitable[NameSource | None]] | None = None,
        no_names: NoNamesConfirmed | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._sleep = sleep  # the waits between rounds and between tries at the database
        self.plans, self.readers = provider_plans(specs, resolver=resolver, transport=transport)
        self.send_plans = send_plans(specs, resolver=resolver, transport=transport)
        self._names = names  # the customer names for the send's leak check (none: nothing is sent)
        self._no_names = no_names  # the owner's word that there are none (an empty list otherwise holds)
        self._sending: EmailSending | None = None
        self._shared: SharedMailboxes | None = None
        self.states = OAuthStates()
        self._database = database
        self._passkeys = passkeys
        self._tenant = tenant
        self._keyring = keyring
        self._clock = clock
        self._sealer = KeySealer(keyring) if keyring is not None else None
        self._classifier = classifier  # gated: it asks data_allowed before each email (ADR-046 slice 4)
        self._topic = topic
        self._transport = transport
        self._sender_names = sender_names  # the customer-name check (G24): fingerprinted at once
        self._task: asyncio.Task[None] | None = None

    def __bool__(self) -> bool:
        return bool(self.plans)

    def desk(self) -> OAuthDesk:
        """The Connectors tab's sign-in part."""
        return OAuthDesk({c: plan.spec for c, plan in self.plans.items()}, self._control_for, self.states)

    async def start(self) -> None:
        """Start reading every live mailbox (needs the vault's master key to open their tokens).

        The reader starts whether or not a mailbox is connected yet (each round lists the live ones), and
        a database that does not answer yet is tried again until it does (:func:`when_ready`).
        """
        if not self.plans:
            return
        if self._keyring is None:
            print("dashboard: no vault master key, so connected mailboxes are not read.")
            return
        self._task = asyncio.create_task(self._read(), name="mailbox-reader")
        print("dashboard: mailboxes connected on the Customize page are read every five minutes.")
        # Fixed wording only: nothing from the model host's row goes into a printed line.
        if self._classifier is None:
            print("dashboard: new emails are sorted by code rules only (no private model may read them).")
        else:
            print(
                "dashboard: new emails are sorted by code rules, and by the chat's model host while it may "
                "have customer data (asked for each email)."
            )

    async def _read(self) -> None:
        """Wait for the database, then read every five minutes until stopped."""
        poller = await when_ready("mailbox reader", self._poller, sleep=self._sleep)
        await poller.run()

    async def _poller(self) -> MailPoller:
        """The reader, made once the database answers (raises ``StoreError`` until then)."""
        db = await self._db()
        store = StoreMail(
            db.scoped(self._tenant), Ledger(db, self._tenant), self.open_secret, frozenset(self.plans),
            sealer=self._sealer,
        )  # fmt: skip
        alert = self.alert if self._topic is not None else None
        kept = StoreRetriage(db.scoped(self._tenant), Ledger(db, self._tenant))
        again = RetriageJob(kept, self._classifier, alert, clock=self._clock)  # the round's spare time only
        triage = TriageJob(kept, self._classifier, alert, clock=self._clock, leftover=again)
        return MailPoller(
            store,
            self.readers,
            clock=self._clock,
            sleep=self._sleep,
            triage=triage,
            sender_names=self._sender_names,
            sends=await self.sending(),
        )

    async def sending(self) -> EmailSending:
        """The core's sender of approved replies (ADR-SEC-002), made once the database is open."""
        if self._sending is None:
            names = None if self._names is None else await self._names()
            self._sending = EmailSending(
                await self._db(), self._tenant, plans=self.send_plans.get, passkeys=self._passkeys,
                names=names, no_names=self._no_names,
                opener=self.open_secret, sealer=self._sealer, clock=self._clock,
            )  # fmt: skip
        return self._sending

    def sends(self) -> EmailSendPages:
        """The drafts page's approve-and-send part."""
        return _LaterSends(self.sending)

    async def _shared_mailboxes(self) -> SharedMailboxes:
        if self._shared is None:
            self._shared = SharedMailboxes(
                await self._db(), self._tenant, plans=self.plans.get, connectors=tuple(self.plans),
                passkeys=self._passkeys, opener=self.open_secret, sealer=self._sealer, clock=self._clock,
            )  # fmt: skip
        return self._shared

    def shared(self) -> SharedMailboxesApi:
        """The Email tab's shared mailboxes of an Outlook connection (ADR-SEC-020)."""
        return _LaterShared(self._shared_mailboxes)

    async def alert(self, title: str, message: str) -> None:
        """Tell the owner's phone about a severe email (no content); raises ``SourceError`` if it fails."""
        if self._topic is None:  # pragma: no cover  # only handed to triage when there is a topic
            return
        async with PushClient(self._topic, transport=self._transport) as push:
            await push.send(title, message, priority="high")

    async def morning_report(
        self, workspace: WorkspaceRow, day: date, zone: ZoneInfo, start: datetime
    ) -> InboxFact | None:
        """Write the workspace's morning email report on its board (once a day) and return it in counts."""
        reporting = EmailReporting(
            await self._db(), self._tenant, connectors=frozenset(self.plans), names=self._reply_names,
            clock=self._clock,
        )  # fmt: skip
        return await reporting.morning(workspace, day=day, zone=zone, start=start)

    async def _reply_names(self) -> ReplyNames:
        """Whether replies are held now: the same check the drafts page and the send make (fresh)."""
        return await reply_names(None if self._names is None else await self._names(), self._no_names)

    async def inbox_fact(self, workspace: WorkspaceRow, since: datetime) -> InboxFact | None:
        """The workspace's emails by class since ``since`` and drafts waiting (the briefing): counts only."""
        db = await self._db()
        scope = db.scoped(self._tenant, workspace.workspace_id)
        counts = await EmailTriageRows(scope).counts(since)
        return inbox_fact(counts, drafts=await Records(scope).count_proposed(EMAIL_THREAD))

    async def close(self) -> None:
        """Stop the reader."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def open_secret(self, slot: SlotKey) -> SecretStr | None:
        """One vault slot opened for one use; ``None`` when it is missing or will not open."""
        if self._keyring is None:
            return None
        db = await self._db()
        credential = CredentialSlot(
            tenant_id=slot.tenant_id, project_id=slot.project_id, connector=slot.connector, name=slot.name,
            environment=slot.environment,
        )  # fmt: skip
        try:
            return await open_credential(
                db.scoped(slot.tenant_id, slot.project_id), self._keyring, credential
            )
        except (BrokerError, VaultError):
            return None

    async def _db(self) -> Database:
        return await self._database()

    def _control_for(self, workspace: WorkspaceRow, limiter: AttemptLimiter) -> ProjectOAuth:
        async def made() -> OAuthControl:
            return OAuthControl(
                await self._db(), self._tenant, workspace.workspace_id, project=workspace.slug,
                plans=self.plans.get, states=self.states, limiter=limiter, sealer=self._sealer,
                passkeys=self._passkeys, opener=self.open_secret,
            )  # fmt: skip

        return _Later(workspace, made)


class LaptopEmailRetriage:
    """Asking for another look at emails the model never classified (0056; opens the database when used)."""

    def __init__(self, database: Callable[[], Awaitable[Database]], tenant: UUID, *, clock: Clock) -> None:
        self._database = database
        self._tenant = tenant
        self._clock = clock
        self._control: RetriageControl | None = None

    async def _made(self) -> RetriageControl:
        if self._control is None:
            self._control = RetriageControl(await self._database(), self._tenant, clock=self._clock)
        return self._control

    async def view(self, workspace_id: UUID, principal: Principal) -> RetriageView:
        """The counts, if this person may see them."""
        return await (await self._made()).view(workspace_id, principal)

    async def ask(self, workspace_id: UUID, principal: Principal) -> RetriageAsk:
        """Mark the emails for another look, if this person may."""
        return await (await self._made()).ask(workspace_id, principal)


__all__ = ["EmailWiring", "LaptopEmailRetriage", "oauth_specs"]
