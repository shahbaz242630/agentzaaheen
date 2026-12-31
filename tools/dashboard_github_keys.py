"""Which GitHub key each GitHub feature reads with: the vaulted connection first, then the start key (G25).

Product documents (``--knowledge``, F12), each workspace page's "Built with"
panel, the Add a project form (G25), the scout, the chat's failed build log
(G27), an agent's ``github.read`` of a pull request or a file and each project's fact sheet read GitHub.
A customer connects GitHub on
Customize → Connectors (F21): a read-only key is sealed in the vault for that
one workspace, with the repository it was made for. Our own server may still
pass ``--github-token-env``. One rule, the same for every feature:

1. A workspace with a working GitHub connection (live or failing, never one
   whose key can now write) is read with that connection's key and its
   repository (the key was made for that repository). The key is opened from
   the vault for that one read: never kept, logged or shown.
2. Otherwise the workspace's saved repository is read with the start key
   (``--github-token-env``), if one was given.
3. Otherwise nothing is read, and the log says to connect GitHub on Connectors.

Add a project lists the repositories every working GitHub connection's key
covers, together with the start key's. A project added with one of them gets a
connection of its own by the owner's signed connect, with the key that covers it
(:meth:`GitHubKeys.held_by_others`, used by ``tools.dashboard_saved_keys`` only).
Each read looks the key up at that moment, so a connection made on the page is used at the next read with no
restart (product documents: at once, as the connection's change wakes their
round).

Each workspace's choice is logged once, and again only when it changes (which
key, never the key itself).
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import SecretStr

from agentzaaheen.core.broker import BrokerError, open_credential
from agentzaaheen.core.policy.connections import ENVIRONMENT, KEY_NAME
from agentzaaheen.core.sdk import REPO_PATTERN, get_logger, say
from agentzaaheen.core.store import (
    Connections,
    Database,
    SealedSecrets,
    SlotKey,
    StoreError,
    WorkspaceRow,
    WorkspaceRows,
)
from agentzaaheen.core.vault import CredentialSlot, Keyring, VaultError

CONNECTOR = "github"
# A connection whose key may be used to read: not one whose key can now change things (it is stopped).
READABLE = frozenset({"live", "failing"})
_REPO = re.compile(REPO_PATTERN)

type Source = Literal["vault", "start"]
# What a read is for, as said in the log line.
type Use = Literal[
    "product documents",
    "Built with panel",
    "repository list",
    "scout",
    "failed build log",
    "agent code read",
    "fact sheet",
    "saved key for a new project",
]

_SOURCE_WORDS: dict[Source, str] = {
    "vault": "the key of its GitHub connection in the vault",
    "start": "the key given at start (--github-token-env)",
}


@dataclass(frozen=True)
class GitHubRead:
    """The key one read uses and the repository it reads (``None``: no repository saved yet)."""

    key: SecretStr
    repo: str | None
    source: Source


@dataclass(frozen=True)
class HeldKey:
    """One key this server holds: another project's (``workspace``), or the one given at start (``None``)."""

    key: SecretStr
    workspace: WorkspaceRow | None

    @property
    def source(self) -> str:
        """Where it is from, as said in a log line (never the key)."""
        return _SOURCE_WORDS["start"] if self.workspace is None else f"{self.workspace.slug}'s connection"


class GitHubVault(Protocol):
    """Where the workspaces' GitHub connections are kept (``VaultGitHub`` in real use)."""

    async def connection(self, workspace_id: UUID) -> tuple[str, SecretStr] | None:
        """The workspace's repository and key, if it has a working GitHub connection."""
        ...

    async def ends(self, workspace_id: UUID) -> datetime | None:
        """When the key of the workspace's GitHub connection ends, if that is known."""
        ...

    async def workspaces(self) -> list[WorkspaceRow]:
        """Every active workspace."""
        ...


class VaultGitHub:
    """The GitHub connections in the vault, each workspace's key opened for one read only."""

    def __init__(self, database: Callable[[], Awaitable[Database]], tenant: UUID, keyring: Keyring) -> None:
        self._database = database
        self._tenant = tenant
        self._keyring = keyring

    async def connection(self, workspace_id: UUID) -> tuple[str, SecretStr] | None:
        """The workspace's repository and key, if it has a working GitHub connection.

        Raises ``StoreError``, ``BrokerError`` or ``VaultError`` when the vault cannot be read just now.
        """
        db = await self._database()
        scope = db.scoped(self._tenant, workspace_id)
        row = await Connections(scope).get(CONNECTOR)
        if row is None or row.status not in READABLE:
            return None
        repo = row.settings.get("repo")
        if not isinstance(repo, str):
            return None
        slot = CredentialSlot(
            tenant_id=self._tenant,
            project_id=workspace_id,
            connector=CONNECTOR,
            name=KEY_NAME,
            environment=ENVIRONMENT,
        )
        return repo, await open_credential(scope, self._keyring, slot)

    async def ends(self, workspace_id: UUID) -> datetime | None:
        """When the key of the workspace's GitHub connection ends (a plain fact: the key is not opened)."""
        slot = SlotKey(self._tenant, workspace_id, CONNECTOR, KEY_NAME, ENVIRONMENT)
        found = await SealedSecrets((await self._database()).scoped(self._tenant, workspace_id)).get(slot)
        return None if found is None else found.expires_at

    async def workspaces(self) -> list[WorkspaceRow]:
        """Every active workspace (for the repository list, which belongs to no workspace yet)."""
        return await WorkspaceRows((await self._database()).scoped(self._tenant)).workspaces()


class GitHubKeys:
    """The one rule for which GitHub key a read uses (see the module's notes)."""

    def __init__(self, start: SecretStr | None = None, vault: GitHubVault | None = None) -> None:
        self._start = start
        self._vault = vault
        self._said: dict[tuple[str, str], Source | None] = {}
        self._log = get_logger("agentzaaheen.github")

    @property
    def possible(self) -> bool:
        """True if GitHub may be read at all: a start key, or a vault where it can be connected."""
        return self._start is not None or self._vault is not None

    async def for_workspace(
        self, workspace: WorkspaceRow, saved: str | None, *, use: Use
    ) -> GitHubRead | None:
        """The key and repository to read ``workspace`` with; ``None`` if GitHub is not connected for it.

        ``saved`` is the repository saved for the workspace (read with the start key only).
        Never raises for the vault: one that cannot be read is said and the start key is tried.
        """
        found = await self._vaulted(workspace, use)
        if found is not None:
            repo, key = found
            read: GitHubRead | None = GitHubRead(key, repo, "vault")
        elif self._start is not None:
            read = GitHubRead(self._start, saved, "start")
        else:
            read = None
        self._say(workspace.slug, use, None if read is None else read.source)
        return read

    async def keys(self) -> list[SecretStr]:
        """Every key that may list repositories: each workspace's vaulted key, then the start key."""
        found: list[SecretStr] = []
        if self._vault is not None:
            try:
                workspaces = await self._vault.workspaces()
            except StoreError as exc:
                say(
                    self._log,
                    "github_vault_unread",
                    workspace="all",
                    use="repository list",
                    code=exc.code.value,
                )
                workspaces = []
            for workspace in workspaces:
                vaulted = await self._vaulted(workspace, "repository list")
                if vaulted is not None:
                    found.append(vaulted[1])
        if self._start is not None:
            found.append(self._start)
        return found

    async def held_by_others(self, workspace: WorkspaceRow) -> AsyncIterator[HeldKey]:
        """Each key a new project may be connected with, opened one at a time; the start key last.

        The key of every other active workspace's working GitHub connection, never ``workspace``'s own.
        For the owner's signed connect only (``tools.dashboard_saved_keys``): no read uses this.
        Raises ``StoreError`` if the workspaces cannot be listed.
        """
        for other in [] if self._vault is None else await self._vault.workspaces():
            if other.workspace_id == workspace.workspace_id:
                continue
            vaulted = await self._vaulted(other, "saved key for a new project")
            if vaulted is not None:
                yield HeldKey(vaulted[1], other)
        if self._start is not None:
            yield HeldKey(self._start, None)

    async def ends(self, held: HeldKey) -> datetime | None:
        """When ``held`` ends, if that is known (never for the start key)."""
        if self._vault is None or held.workspace is None:
            return None
        return await self._vault.ends(held.workspace.workspace_id)

    async def _vaulted(self, workspace: WorkspaceRow, use: Use) -> tuple[str, SecretStr] | None:
        if self._vault is None:
            return None
        try:
            found = await self._vault.connection(workspace.workspace_id)
        except (StoreError, BrokerError, VaultError) as exc:
            say(self._log, "github_vault_unread", workspace=workspace.slug, use=use, code=exc.code.value)
            return None
        if found is not None and _REPO.fullmatch(found[0]) is None:
            return None  # the connect flow checks it; never send an odd name to GitHub
        return found

    def _say(self, slug: str, use: Use, source: Source | None) -> None:
        """Say which key a workspace's reads use, once, and again only when that changes."""
        where = (slug, use)
        if where in self._said and self._said[where] == source:
            return
        self._said[where] = source
        if source is None:
            say(self._log, "github_not_connected", workspace=slug, use=use)
        else:
            say(self._log, "github_key_chosen", workspace=slug, use=use, source=_SOURCE_WORDS[source])
