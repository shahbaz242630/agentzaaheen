"""Moving the keys we kept outside the vault into it, once (F21 slice 7).

Before F21 the dashboard read Paddle, GitHub and Supabase with keys from
environment variables named by its flags (on our server: systemd credentials).
Each such key moves into the vault as a connection, exactly as if the owner had
pasted it on the Connect page:

- **On the laptop** the Customize page lists the keys it could import; the owner
  ticks the box for each service that allows no write probe (Paddle) and touches
  Windows Hello **once**. That one signature covers the whole list: every item's
  connect purpose (workspace, connector, settings, a short hash of its key, and
  ``:attested`` where the owner gave their word) joined, hashed, and counted
  (:func:`import_purpose`). The keys are read by the server process itself
  (never sent through the browser), and the list is read again for the import,
  so a key that changed in between makes the signature fit nothing.
- **On our server** there is no passkey: ``tools.import_connector_keys`` reads
  the systemd credentials once, and each item is audited as
  ``system:server-import`` (the CEO's accepted exception, 5 Dec 2026).

Either way each key runs the full proof (:meth:`ConnectorControl.import_key`):
its shape, its settings, the read and write probes (or the owner's word), and
only then is it sealed with its connection and audit entry in one transaction.
A failed item is named and stores nothing; it never stops the others.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.connections import (
    SERVER_IMPORT,
    ConnectorControl,
    ConnectOutcome,
    ConnectVerdict,
    SettingValue,
    connect_purpose,
)
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import KeyReason, KeyVerdict, get_logger, say
from agentzaaheen.core.store import WorkspaceRow

MAX_IMPORT = 20  # one signature covers at most this many keys
_HASH_CHARS = 16
NOTHING_TO_IMPORT = "connections.nothing_to_import"
TOO_MANY = "connections.too_many_to_import"
_READ_REASONS = frozenset({KeyReason.READ_REFUSED, KeyReason.READ_FAILED})


@dataclass(frozen=True)
class ImportItem:
    """One key to import: where it goes, its settings, where it is kept now (a name, never the key)."""

    workspace: WorkspaceRow
    connector: str
    settings: Mapping[str, SettingValue]
    source: str  # the environment variable or systemd credential's name
    key: SecretStr = field(repr=False)
    attested: bool = False  # the owner's word that the key has only the read permissions listed

    def purpose(self) -> str:
        """This item's connect purpose, as a connect from the page would sign it."""
        return connect_purpose(
            self.workspace.workspace_id, self.connector, self.settings, self.key, attested=self.attested
        )


@dataclass(frozen=True)
class ImportLine:
    """How one item went, in plain words. Never the key."""

    project: str
    connector: str
    source: str
    outcome: ConnectOutcome

    @property
    def imported(self) -> bool:
        """Whether the key is now in the vault and the connection made."""
        return self.outcome.verdict is ConnectVerdict.DONE


def import_purpose(items: Sequence[ImportItem]) -> str:
    """The purpose one Windows Hello touch signs for the whole list: it fits no other list, key or word."""
    joined = "\n".join(sorted(item.purpose() for item in items))
    short = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:_HASH_CHARS]
    return f"step:conn-import:{len(items)}:{short}"


ControlFor = Callable[[WorkspaceRow], ConnectorControl]


class KeyImport:
    """Imports a list of keys: signed once by the owner on the laptop, or by the server's one-time tool."""

    def __init__(self, control_for: ControlFor, *, passkeys: StepUp | None) -> None:
        self._control_for = control_for
        self._passkeys = passkeys
        self._log = get_logger("agentzaaheen.connections")

    async def options(self, items: Sequence[ImportItem]) -> dict[str, object]:
        """Windows Hello options that sign exactly this list."""
        _check_size(items)
        if self._passkeys is None:
            raise PasskeyError(ConnectVerdict.NO_VAULT.value)
        return await self._passkeys.step_up_options(import_purpose(items))

    async def signed(
        self,
        items: Sequence[ImportItem],
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        now: datetime,
    ) -> list[ImportLine] | ConnectVerdict:
        """Import ``items`` once ``principal`` signed exactly this list with Windows Hello; else why not.

        Nothing is stored when it is refused.
        """
        _check_size(items)
        if not _may_connect(principal, now):
            return ConnectVerdict.NOT_ALLOWED
        if credential is None:
            return ConnectVerdict.NEEDS_PASSKEY
        if self._passkeys is None:
            return ConnectVerdict.NO_VAULT
        at = await self._passkeys.step_up(import_purpose(items), credential, by=principal)
        if at is None:
            return ConnectVerdict.PASSKEY_FAILED
        if not _may_connect(principal, at):
            return ConnectVerdict.NOT_ALLOWED
        return await self._run(items, actor=principal.actor, kind="environment variables", now=now)

    async def from_server(self, items: Sequence[ImportItem], *, now: datetime) -> list[ImportLine]:
        """Our server's one-time import from its systemd credentials (no passkey: the accepted exception)."""
        _check_size(items)
        return await self._run(items, actor=SERVER_IMPORT, kind="systemd credentials", now=now)

    async def _run(
        self, items: Sequence[ImportItem], *, actor: str, kind: str, now: datetime
    ) -> list[ImportLine]:
        say(self._log, "connector_import_started", count=len(items), kind=kind, actor=actor)
        lines = []
        for item in items:
            control = self._control_for(item.workspace)
            outcome = await control.import_key(
                item.connector, item.settings, item.key, actor=actor, now=now, attested=item.attested
            )
            lines.append(ImportLine(item.workspace.slug, item.connector, item.source, outcome))
            self._said(item, outcome)
        return lines

    def _said(self, item: ImportItem, outcome: ConnectOutcome) -> None:
        project = item.workspace.slug
        if outcome.verdict is ConnectVerdict.DONE:
            say(self._log, "connector_imported", source=item.connector, project=project)
            return
        kind, status, code = _failed_probe(outcome.key)
        say(self._log, "connector_import_refused", source=item.connector, project=project,
            reason=outcome.verdict.value, kind=kind, status=status, code=code)  # fmt: skip


def _may_connect(principal: Principal, signed_at: datetime) -> bool:
    """Whether ``principal``, on the dashboard, may connect with a passkey signed at ``signed_at``."""
    decision = authorize(
        principal.role, Operation.CONNECT_CONNECTOR, Channel.DASHBOARD, step_up_at=signed_at, now=signed_at
    )
    return decision.allowed


def _check_size(items: Sequence[ImportItem]) -> None:
    if not items:
        raise PasskeyError(NOTHING_TO_IMPORT)
    if len(items) > MAX_IMPORT:
        raise PasskeyError(TOO_MANY)


def _failed_probe(verdict: KeyVerdict | None) -> tuple[str, str, str]:
    """The probe that refused the key: its kind, status and code ("not run" when no probe ran)."""
    if verdict is None:
        return "not run", "none", "none"
    failed = verdict.read if verdict.reason in _READ_REASONS else verdict.write
    status = "none" if failed.status is None else str(failed.status)
    return failed.probe.value, status, failed.code or "no code"
