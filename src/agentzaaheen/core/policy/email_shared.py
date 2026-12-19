"""An Outlook connection's shared mailboxes: listed, added and removed by the owner (ADR-SEC-020).

When the owner connected Outlook with "Also read shared mailboxes" (``email_mailboxes.shared_read``), the
grant holds delegated ``Mail.Read.Shared``: it opens only mailboxes the signed-in person already has Full
Access to in Exchange, and having it reads nothing on its own. :class:`SharedMailboxes` keeps the list of
those to read, per connection, at most :data:`~agentzaaheen.core.sdk.email.MAX_SHARED_MAILBOXES`:

- :meth:`SharedMailboxes.page`: each shared-capable connection of the workspace, whether it opted in, and its
  listed shared mailboxes with their last check, for the people who may read the emails (owners and admins:
  ``READ_EMAIL_DRAFT``). The addresses are the team's own, shown here and nowhere else.
- :meth:`SharedMailboxes.add`: the **owner** with their own passkey signing exactly this change
  (``step:email-shared:{workspace}:{connector}:add:{hash of the address}``; ``ADD_SHARED_MAILBOX``). The
  address is checked strictly first; the connection must be live and opted in. Then one proof: a fresh token
  whose grant is still exactly the reader's set, and one listing of at most one message id in that
  mailbox's Inbox. Graph's 403 or 404 there means the signed-in account has no Full Access to it, said in
  plain words; nothing is kept. Only then is it listed (its mail read from now on), audited in the same
  transaction, with its display name when Graph gives one (:class:`SharedNamer`, migration 0070; the
  poller fills it in later for one that had none). A name that cannot be read never stops the add.
- :meth:`SharedMailboxes.remove`: the owner with their passkey (``REMOVE_SHARED_MAILBOX``,
  ``...:remove:...``). Its reads stop at once; the emails already read stay under the normal 30-day body
  rule. Audited.

Every attempt is audited (``email.shared_mailbox_added`` / ``email.shared_mailbox_removed``, a refusal too)
with the shared mailbox as a short hash of its address (``mailbox_ref``, the same hash Windows Hello signs):
the audit log refuses any address (``contains_sensitive``), so the hash ties the entry to the owner's list
without holding one. Log lines name the kind of event and its code only, never an address.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.connections import ENVIRONMENT, Sealer
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.email_connect import REFRESH_SLOT, SECRET_SLOT, TOKEN_DAYS, OAuthPlan
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.sdk.email import (
    MAX_SHARED_MAILBOXES,
    ScopeVerdict,
    TokenGrant,
    judge_grant,
    shared_mailbox_address,
)
from agentzaaheen.core.store import Connections, Database, Scoped, SlotKey
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.email import Mailboxes, SharedAdded
from agentzaaheen.core.store.email_sends import EmailSenders

ADDED_ACTION = "email.shared_mailbox_added"
REMOVED_ACTION = "email.shared_mailbox_removed"
NO_ACCESS_STATUSES = frozenset({403, 404})  # Graph: no Full Access to that mailbox, or no such mailbox
ROTATING = frozenset({"microsoft"})  # providers whose refresh answers a new refresh token to keep
_HASH_CHARS = 16

type Change = Literal["add", "remove"]
type Opener = Callable[[SlotKey], Awaitable[SecretStr | None]]
type SharedPlans = Callable[[str], OAuthPlan | None]


class SharedVerdict(StrEnum):
    """How an add or a remove ended. Safe to log, audit and show (each has plain words)."""

    ADDED = "email_shared.added"
    REMOVED = "email_shared.removed"
    NOT_ALLOWED = "email_shared.not_allowed"
    BAD_ADDRESS = "email_shared.bad_address"
    NOT_OFFERED = "email_shared.not_offered"
    NOT_CONNECTED = "email_shared.not_connected"
    NOT_OPTED_IN = "email_shared.not_opted_in"
    OWN_MAILBOX = "email_shared.own_mailbox"
    ALREADY = "email_shared.already_listed"
    TOO_MANY = "email_shared.too_many"
    NOT_LISTED = "email_shared.not_listed"
    NEEDS_PASSKEY = "email_shared.needs_passkey"
    PASSKEY_FAILED = "email_shared.passkey_failed"
    NO_VAULT = "email_shared.no_vault"
    RECONNECT = "email_shared.reconnect_needed"
    NO_ACCESS = "email_shared.no_access"
    UNREACHABLE = "email_shared.unreachable"


_RECONNECT_WORDS = "reconnect Outlook with 'Also read shared mailboxes' ticked first"
SAYS: dict[SharedVerdict, str] = {
    SharedVerdict.ADDED: "Added. Its new emails are read from now on, within a few minutes.",
    SharedVerdict.REMOVED: "Removed. Agent Zaaheen stopped reading it; emails already read go after 30 days "
    "as usual.",
    SharedVerdict.NOT_ALLOWED: "Only the owner, signed in on the dashboard, can change the shared mailboxes.",
    SharedVerdict.BAD_ADDRESS: "That does not look like a mailbox's address. Type it as name@yourdomain.com.",
    SharedVerdict.NOT_OFFERED: "This mailbox's service cannot read shared mailboxes.",
    SharedVerdict.NOT_CONNECTED: "Outlook is not connected and working for this project. Connect it first.",
    SharedVerdict.NOT_OPTED_IN: "This Outlook connection cannot read shared mailboxes yet: "
    f"{_RECONNECT_WORDS}.",
    SharedVerdict.OWN_MAILBOX: "That is the connected mailbox itself: it is already read.",
    SharedVerdict.ALREADY: "That shared mailbox is already on the list.",
    SharedVerdict.TOO_MANY: f"At most {MAX_SHARED_MAILBOXES} shared mailboxes can be read per connection. "
    "Remove one first.",
    SharedVerdict.NOT_LISTED: "That shared mailbox is not on the list.",
    SharedVerdict.NEEDS_PASSKEY: "Confirm with Windows Hello to continue.",
    SharedVerdict.PASSKEY_FAILED: "Windows Hello did not confirm this exact change, so nothing changed.",
    SharedVerdict.NO_VAULT: "It cannot be changed right now: the vault or Windows Hello is not set up here.",
    SharedVerdict.RECONNECT: "Microsoft no longer gives this connection exactly the access it asked for, "
    f"so nothing was added: {_RECONNECT_WORDS}.",
    SharedVerdict.NO_ACCESS: "The signed-in account has no Full Access to that mailbox in Exchange (or no "
    "such mailbox exists), so it was not added. Ask your Microsoft 365 admin to give that account Full "
    f"Access to it; if you connected Outlook without 'Also read shared mailboxes', {_RECONNECT_WORDS}.",
    SharedVerdict.UNREACHABLE: "Microsoft could not be reached to check that mailbox, so it was not added. "
    "Try again in a few minutes.",
}
_STORED: dict[SharedAdded, SharedVerdict] = {
    "added": SharedVerdict.ADDED,
    "already": SharedVerdict.ALREADY,
    "too_many": SharedVerdict.TOO_MANY,
    "not_opted_in": SharedVerdict.NOT_OPTED_IN,
}


@runtime_checkable
class SharedProbe(Protocol):
    """One listing of at most one message in a shared mailbox's Inbox (``OutlookClient`` in real use)."""

    async def any_message(self, token: SecretStr, *, mailbox: str | None = None) -> int:
        """How many message ids one listing of at most one gives; ``SourceError`` if Graph refuses."""
        ...


@runtime_checkable
class SharedNamer(Protocol):
    """A shared mailbox's display name (``OutlookClient`` in real use): cleaned, or ``None`` if unknown."""

    async def shared_name(self, token: SecretStr, *, mailbox: str) -> str | None:
        """Its display name as Graph gives it; ``SourceError`` if Graph refuses."""
        ...


@dataclass(frozen=True)
class SharedRowView:
    """One listed shared mailbox as the Email tab shows it (to owners and admins): the team's own address."""

    address: str
    added_at: datetime
    last_poll_at: datetime | None
    last_poll_code: str | None
    display_name: str | None = None  # its own display name from Graph (0070); None: the address alone


@dataclass(frozen=True)
class SharedConnection:
    """One shared-capable connection here: its mailbox, whether it opted in, and its shared mailboxes."""

    connector: str
    address: str | None
    opted_in: bool
    live: bool
    mailboxes: tuple[SharedRowView, ...] = ()
    # Its sender is live and was added with "Also reply from shared mailboxes" (ADR-SEC-002 amendment b).
    replies: bool = False


@dataclass(frozen=True)
class SharedPage:
    """The Email tab's shared-mailbox section."""

    may_read: bool
    may_change: bool
    limit: int = MAX_SHARED_MAILBOXES
    connections: tuple[SharedConnection, ...] = ()


@dataclass(frozen=True)
class SharedOutcome:
    """How a change ended, in plain words."""

    verdict: SharedVerdict
    says: str

    @property
    def done(self) -> bool:
        """True when the list changed."""
        return self.verdict in {SharedVerdict.ADDED, SharedVerdict.REMOVED}


@dataclass(frozen=True)
class _Ready:
    """What a checked change needs: the plan, the connection's client and directory, the clean address."""

    plan: OAuthPlan = field(repr=False)
    address: str = field(repr=False)
    client_id: str
    tenant: str | None


def _short(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_HASH_CHARS]


def mailbox_ref(address: str) -> str:
    """A shared mailbox as the audit log names it: a short hash (the audit log never holds an address)."""
    return _short(address)


def shared_purpose(workspace_id: UUID, connector: str, change: Change, address: str) -> str:
    """What Windows Hello signs: this change of this shared mailbox (address hashed) on this connection."""
    return f"step:email-shared:{workspace_id}:{connector}:{change}:{_short(address)}"


class SharedMailboxes:
    """One tenant's shared-mailbox lists, per workspace and connection (ADR-SEC-020)."""

    def __init__(  # noqa: PLR0913  # the store, whose, and each part handed in
        self,
        db: Database,
        tenant_id: UUID,
        *,
        plans: SharedPlans,
        connectors: Sequence[str],
        passkeys: StepUp | None,
        opener: Opener,
        sealer: Sealer | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._plans = plans
        self._connectors = tuple(connectors)  # the sign-in connectors, in the order the page lists them
        self._passkeys = passkeys
        self._opener = opener
        self._sealer = sealer
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.email")

    def _scope(self, workspace_id: UUID) -> Scoped:
        return self._db.scoped(self._tenant, workspace_id)

    def _slot(self, workspace_id: UUID, connector: str, name: str) -> SlotKey:
        return SlotKey(self._tenant, workspace_id, connector, name, ENVIRONMENT)

    def _may(
        self, principal: Principal, operation: Operation, signed: datetime | None, now: datetime
    ) -> bool:
        return authorize(principal.role, operation, Channel.DASHBOARD, step_up_at=signed, now=now).allowed

    # ---- the page

    async def page(self, workspace_id: UUID, principal: Principal) -> SharedPage:
        """Each shared-capable connection here, for those who may read the emails."""
        now = self._clock()
        may_read = self._may(principal, Operation.READ_EMAIL_DRAFT, None, now)
        may_change = self._may(principal, Operation.ADD_SHARED_MAILBOX, now, now)
        if not may_read:
            return SharedPage(may_read=False, may_change=False)
        scope = self._scope(workspace_id)
        found: list[SharedConnection] = []
        for connector in self._connectors:
            plan = self._plans(connector)
            if plan is None or not plan.shared_scopes:
                continue
            row = await Connections(scope).get(connector)
            if row is None or row.status == "removed":
                continue
            mailboxes = Mailboxes(scope)
            box = await mailboxes.get(connector)
            listed = await mailboxes.shared(connector) if box is not None else []
            sender = await EmailSenders(scope).get(connector) if box is not None else None
            found.append(
                SharedConnection(
                    connector=connector,
                    address=None if box is None else box.address,
                    opted_in=box is not None and box.shared_read,
                    live=row.status == "live",
                    mailboxes=tuple(
                        SharedRowView(s.address, s.added_at, s.last_poll_at, s.last_poll_code, s.display_name)
                        for s in listed
                    ),
                    replies=sender is not None and sender.status == "live" and sender.shared_send,
                )
            )
        return SharedPage(may_read=True, may_change=may_change, connections=tuple(found))

    # ---- add and remove

    async def options(
        self, workspace_id: UUID, connector: str, address: str, change: Change, principal: Principal
    ) -> dict[str, object]:
        """Windows Hello options to sign exactly this change, if allowed now (else ``PasskeyError``)."""
        now = self._clock()
        checked = await self._checked(workspace_id, connector, address, change, principal=principal, now=now)
        if isinstance(checked, SharedVerdict):
            raise PasskeyError(checked.value)
        if self._passkeys is None:
            raise PasskeyError(SharedVerdict.NO_VAULT.value)
        return await self._passkeys.step_up_options(
            shared_purpose(workspace_id, connector, change, checked.address)
        )

    async def add(
        self,
        workspace_id: UUID,
        connector: str,
        address: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SharedOutcome:
        """List one shared mailbox once the owner signed it and one read proved access (see the module)."""
        now = self._clock()
        refuse = self._refuser(workspace_id, connector, "add", principal, now)
        checked = await self._checked(workspace_id, connector, address, "add", principal=principal, now=now)
        if isinstance(checked, SharedVerdict):
            return await refuse(checked, None)
        signed = await self._signed(
            workspace_id, connector, "add", checked.address, credential=credential, principal=principal
        )
        if isinstance(signed, SharedVerdict):
            return await refuse(signed, None)
        if not self._may(principal, Operation.ADD_SHARED_MAILBOX, signed, max(now, signed)):
            return await refuse(SharedVerdict.NOT_ALLOWED, None)
        proof = await self._proven(workspace_id, checked, now)
        if isinstance(proof, SharedVerdict):
            return await refuse(proof, checked.address)
        name = await self._name(checked, proof)

        def audit(stored: SharedAdded) -> AuditBuild:
            verdict = _STORED[stored]
            return self._ledger.chained(
                self._draft(
                    workspace_id,
                    connector,
                    ADDED_ACTION,
                    verdict,
                    actor=principal.actor,
                    now=now,
                    address=checked.address,
                )
            )

        stored = await Mailboxes(self._scope(workspace_id)).add_shared(
            connector, checked.address, by=principal.actor, at=now, audit=audit, name=name
        )
        verdict = _STORED[stored]
        self._said(connector, "add", verdict, principal.actor)
        return SharedOutcome(verdict, SAYS[verdict])

    async def remove(
        self,
        workspace_id: UUID,
        connector: str,
        address: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SharedOutcome:
        """Stop reading one shared mailbox at once, once the owner signed it; audited."""
        now = self._clock()
        refuse = self._refuser(workspace_id, connector, "remove", principal, now)
        checked = await self._checked(
            workspace_id, connector, address, "remove", principal=principal, now=now
        )
        if isinstance(checked, SharedVerdict):
            return await refuse(checked, None)
        signed = await self._signed(
            workspace_id, connector, "remove", checked.address, credential=credential, principal=principal
        )
        if isinstance(signed, SharedVerdict):
            return await refuse(signed, None)
        if not self._may(principal, Operation.REMOVE_SHARED_MAILBOX, signed, max(now, signed)):
            return await refuse(SharedVerdict.NOT_ALLOWED, None)

        def audit(removed: bool) -> AuditBuild:
            verdict = SharedVerdict.REMOVED if removed else SharedVerdict.NOT_LISTED
            return self._ledger.chained(
                self._draft(
                    workspace_id,
                    connector,
                    REMOVED_ACTION,
                    verdict,
                    actor=principal.actor,
                    now=now,
                    address=checked.address,
                )
            )

        removed = await Mailboxes(self._scope(workspace_id)).remove_shared(
            connector, checked.address, audit=audit
        )
        verdict = SharedVerdict.REMOVED if removed else SharedVerdict.NOT_LISTED
        self._said(connector, "remove", verdict, principal.actor)
        return SharedOutcome(verdict, SAYS[verdict])

    # ---- the rules

    async def _checked(  # noqa: PLR0911, PLR0913  # one return per rule; where, which, what, who, when
        self,
        workspace_id: UUID,
        connector: str,
        address: str,
        change: Change,
        *,
        principal: Principal,
        now: datetime,
    ) -> _Ready | SharedVerdict:
        """Every rule needing no network or passkey, in order; the first that fails is the answer."""
        operation = Operation.ADD_SHARED_MAILBOX if change == "add" else Operation.REMOVE_SHARED_MAILBOX
        if not self._may(principal, operation, now, now):  # would a fresh passkey of theirs be enough?
            return SharedVerdict.NOT_ALLOWED
        clean = shared_mailbox_address(address)
        if clean is None:
            return SharedVerdict.BAD_ADDRESS
        plan = self._plans(connector)
        if plan is None or not plan.shared_scopes or not isinstance(plan.mailbox, SharedProbe):
            return SharedVerdict.NOT_OFFERED
        scope = self._scope(workspace_id)
        row = await Connections(scope).get(connector)
        mailboxes = Mailboxes(scope)
        box = await mailboxes.get(connector)
        client_id = None if row is None else row.settings.get("client_id")
        tenant = None if row is None else row.settings.get("tenant")
        ready = _Ready(plan, clean, str(client_id), tenant if isinstance(tenant, str) else None)
        if change == "remove":
            return ready
        if row is None or row.status != "live" or box is None or not isinstance(client_id, str):
            return SharedVerdict.NOT_CONNECTED
        if not box.shared_read:
            return SharedVerdict.NOT_OPTED_IN
        if clean == box.address:
            return SharedVerdict.OWN_MAILBOX
        listed = {s.address for s in await mailboxes.shared(connector)}
        if clean in listed:
            return SharedVerdict.ALREADY
        if len(listed) >= MAX_SHARED_MAILBOXES:
            return SharedVerdict.TOO_MANY
        return ready

    async def _signed(  # noqa: PLR0913  # where, which change of which address, the signature, who
        self,
        workspace_id: UUID,
        connector: str,
        change: Change,
        address: str,
        *,
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> datetime | SharedVerdict:
        """When this person's own passkey signed exactly this change, or why not."""
        if credential is None:
            return SharedVerdict.NEEDS_PASSKEY
        if self._passkeys is None:
            return SharedVerdict.NO_VAULT
        purpose = shared_purpose(workspace_id, connector, change, address)
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        return SharedVerdict.PASSKEY_FAILED if signed is None else signed

    async def _proven(  # noqa: PLR0911  # one return per rule
        self, workspace_id: UUID, ready: _Ready, now: datetime
    ) -> SharedVerdict | SecretStr:
        """A fresh token whose grant is exactly the opted-in set, one listing in the mailbox: the token."""
        plan, connector = ready.plan, ready.plan.connector
        refresh = await self._opener(self._slot(workspace_id, connector, REFRESH_SLOT))
        secret = await self._opener(self._slot(workspace_id, connector, SECRET_SLOT))
        if refresh is None or secret is None:
            return SharedVerdict.RECONNECT
        try:
            answer = await plan.provider_for(ready.tenant).refresh(
                client_id=ready.client_id, client_secret=secret, refresh_token=refresh
            )
        except SourceError:
            return SharedVerdict.UNREACHABLE
        if not isinstance(answer, TokenGrant):
            return SharedVerdict.RECONNECT
        if judge_grant(plan.provider_name, plan.scopes_for(True), answer.scopes) is not ScopeVerdict.EXACT:
            return SharedVerdict.RECONNECT  # the reader's own check stops it at its next round
        await self._keep_rotated(workspace_id, plan, refresh, answer, now)
        probe = plan.mailbox
        if not isinstance(probe, SharedProbe):  # pragma: no cover  # checked with the other rules
            return SharedVerdict.NOT_OFFERED
        try:
            await probe.any_message(answer.access_token, mailbox=ready.address)
        except SourceError as exc:
            return SharedVerdict.NO_ACCESS if exc.status in NO_ACCESS_STATUSES else SharedVerdict.UNREACHABLE
        return answer.access_token

    async def _name(self, ready: _Ready, token: SecretStr) -> str | None:
        """The proven mailbox's display name, if Graph gives one; ``None`` otherwise (never stops the add)."""
        namer = ready.plan.mailbox
        if not isinstance(namer, SharedNamer):
            return None
        try:
            return await namer.shared_name(token, mailbox=ready.address)
        except SourceError as exc:
            say(self._log, "email_shared_name_unread", source=ready.plan.connector, code=exc.reason_code)
            return None

    async def _keep_rotated(
        self, workspace_id: UUID, plan: OAuthPlan, old: SecretStr, grant: TokenGrant, now: datetime
    ) -> None:
        """Microsoft rotates refresh tokens: keep the new one in place of the old (the old still works)."""
        new = grant.refresh_token
        if plan.provider_name not in ROTATING or new is None or self._sealer is None:
            return
        if new.get_secret_value() == old.get_secret_value():
            return
        slot = self._slot(workspace_id, plan.connector, REFRESH_SLOT)
        sealed = self._sealer.seal(slot, new, expires_at=now + timedelta(days=TOKEN_DAYS), access="read_only")
        await Mailboxes(self._scope(workspace_id)).rotate_token(plan.connector, sealed)

    # ---- what is kept and said

    def _refuser(
        self, workspace_id: UUID, connector: str, change: Change, principal: Principal, now: datetime
    ) -> Callable[[SharedVerdict, str | None], Awaitable[SharedOutcome]]:
        async def refuse(verdict: SharedVerdict, address: str | None) -> SharedOutcome:
            if verdict is not SharedVerdict.NEEDS_PASSKEY:  # asking for the passkey is not a refusal
                action = ADDED_ACTION if change == "add" else REMOVED_ACTION
                await self._ledger.record(
                    self._draft(
                        workspace_id,
                        connector,
                        action,
                        verdict,
                        actor=principal.actor,
                        now=now,
                        address=address,
                    )
                )
                self._said(connector, change, verdict, principal.actor)
            return SharedOutcome(verdict, SAYS[verdict])

        return refuse

    def _said(self, connector: str, change: Change, verdict: SharedVerdict, actor: str) -> None:
        say(self._log, "email_shared_mailbox_changed", source=connector, stage=change, verdict=verdict.value,
            actor=actor)  # fmt: skip

    def _draft(  # noqa: PLR0913  # each is a separate audit field
        self,
        workspace_id: UUID,
        connector: str,
        action: str,
        verdict: SharedVerdict,
        *,
        actor: str,
        now: datetime,
        address: str | None,
    ) -> AuditDraft:
        good = verdict in {SharedVerdict.ADDED, SharedVerdict.REMOVED}
        details: dict[str, str | int | bool | None] = {"verdict": verdict.value}
        if address is not None:  # which one, as a short hash: the audit log never holds an address
            details["mailbox_ref"] = mailbox_ref(address)
        return AuditDraft(
            at=now,
            actor=actor,
            action=action,
            outcome=AuditOutcome.ALLOW if good else AuditOutcome.DENY,
            reason_code=verdict.value,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=f"connector:{connector}",
            details=details,
        )


__all__ = [
    "ADDED_ACTION",
    "REMOVED_ACTION",
    "SAYS",
    "SharedConnection",
    "SharedMailboxes",
    "SharedNamer",
    "SharedOutcome",
    "SharedPage",
    "SharedProbe",
    "SharedRowView",
    "SharedVerdict",
    "mailbox_ref",
    "shared_purpose",
]
