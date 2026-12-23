"""Setting up a project's GitHub publisher: connect its key, change its folder, disconnect (ADR-SEC-024).

The publisher is a second key beside the read-only GitHub connector and never instead of it: a fine-grained
token for **one** repository that may read and write its contents and pull requests. GitHub has no permission
that only opens pull requests, so this key could also change files or merge (the accepted risk, point 7): what
holds it back is this code and the repository's own branch protection, and the page says so.

- **Connect** (or a new key, repository or folder in place of the old): the owner, with their passkey on
  exactly this repository, folder and key (hashed). Before anything is stored the key is proven at GitHub
  with calls that change nothing (:meth:`PublishHost.look`, :meth:`PublishHost.prove`): it sees the
  repository, can write contents and pull requests, and cannot do what was never asked for. The key is then
  sealed, the row written and the audit entry added in one transaction. A classic token is refused by its
  shape, before anything is sent.
- **Change the folder**: the owner, with their passkey on exactly that folder.
- **Disconnect**: an owner or admin, one click; the key is deleted.

What GitHub cannot be asked safely stays a sentence on the page: whether the key also has the Workflows
permission (no harmless call shows it), and whether it was made for more than this repository (every
fine-grained token may read all public ones, so a list of repositories proves nothing).

Audit entries (``publisher.*``) and log lines carry codes and who, never the key, the repository or the
folder.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.connections import DEFAULT_KEY_DAYS, ENVIRONMENT, AttemptLimiter, Sealer
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.policy.publish_file import clean_folder
from agentzaaheen.core.sdk import REPO_PATTERN, SourceError, get_logger, say
from agentzaaheen.core.sdk.publish import (
    CLASSIC_KEY,
    CONNECTOR,
    KEY_PATTERN,
    TOKEN_SLOT,
    Protection,
    RepoFacts,
    Step,
    Trace,
)
from agentzaaheen.core.store import Database, SealedSecrets, SlotKey
from agentzaaheen.core.store.publications import PublisherRow, Publishers

_REPO = re.compile(REPO_PATTERN)


class PublisherCode(StrEnum):
    """What came of a change to a project's publisher. Safe to log, audit and show."""

    DONE = "publisher.done"
    NOT_ALLOWED = "publisher.not_allowed"
    NEEDS_PASSKEY = "publisher.needs_passkey"
    PASSKEY_FAILED = "publisher.passkey_failed"
    NO_VAULT = "publisher.no_vault"
    RATE_LIMITED = "publisher.rate_limited"
    NOT_CONNECTED = "publisher.not_connected"
    BAD_REPO = "publisher.bad_repo"
    BAD_FOLDER = "publisher.bad_folder"
    BAD_KEY = "publisher.bad_key"
    CLASSIC_KEY = "publisher.classic_key"
    KEY_REFUSED = "publisher.key_refused"
    REPO_NOT_FOUND = "publisher.repo_not_found"
    REPO_MOVED = "publisher.repo_moved"
    REPO_ARCHIVED = "publisher.repo_archived"
    ODD_BRANCH = "publisher.odd_branch"
    EMPTY_REPO = "publisher.empty_repo"
    NEEDS_CONTENTS = "publisher.needs_contents"
    NEEDS_PULL_REQUESTS = "publisher.needs_pull_requests"
    KEY_TOO_WIDE = "publisher.key_too_wide"
    NO_CLEAR_ANSWER = "publisher.no_clear_answer"
    UNREACHABLE = "publisher.unreachable"


_KEPT = "Nothing was saved."
PUBLISHER_SAYS: dict[PublisherCode, str] = {
    PublisherCode.DONE: "Done.",
    PublisherCode.NOT_ALLOWED: "Only the owner can connect GitHub publishing or change its folder. An "
    "owner or admin can disconnect it.",
    PublisherCode.NEEDS_PASSKEY: "Confirm with your passkey to continue.",
    PublisherCode.PASSKEY_FAILED: f"Your passkey did not confirm this exact change. {_KEPT}",
    PublisherCode.NO_VAULT: "Keys cannot be saved right now: the vault or passkeys are not set up on the "
    "server.",
    PublisherCode.RATE_LIMITED: "There were too many tries in the last few minutes. Wait a little, then "
    "try again.",
    PublisherCode.NOT_CONNECTED: "GitHub publishing is not connected for this project.",
    PublisherCode.BAD_REPO: "Write the repository as owner/name, for example my-company/website.",
    PublisherCode.BAD_FOLDER: "Write a plain folder in the repository, for example content/blog: letters, "
    "digits, dots, dashes and underscores, no hidden folder and no '..'.",
    PublisherCode.BAD_KEY: "That is not a GitHub fine-grained token (it starts github_pat_). Copy the "
    "whole token.",
    PublisherCode.CLASSIC_KEY: "That is a classic GitHub token, which reaches every repository you can. "
    "Make a fine-grained token for this one repository instead (it starts github_pat_).",
    PublisherCode.KEY_REFUSED: f"GitHub refused the key (it is wrong, expired or was revoked). {_KEPT}",
    PublisherCode.REPO_NOT_FOUND: "GitHub does not show this repository to this key. Check the name, and "
    "that the key was made for this repository.",
    PublisherCode.REPO_MOVED: "The repository was renamed or moved. Use its new name.",
    PublisherCode.REPO_ARCHIVED: "The repository is archived on GitHub, so nothing can be added to it.",
    PublisherCode.ODD_BRANCH: "The repository's default branch could not be read, or its name holds "
    "unusual characters.",
    PublisherCode.EMPTY_REPO: "The repository has no files yet. Add a first file on GitHub, then try again.",
    PublisherCode.NEEDS_CONTENTS: "The key may not write files. On GitHub give it Contents: Read and "
    "write, then try again.",
    PublisherCode.NEEDS_PULL_REQUESTS: "The key may not open pull requests. On GitHub give it Pull "
    "requests: Read and write, then try again.",
    PublisherCode.KEY_TOO_WIDE: "The key can do more than publishing needs (settings, deployments or "
    f"Actions variables). {_KEPT} Make one with only Contents and Pull requests: Read and write.",
    PublisherCode.NO_CLEAR_ANSWER: "GitHub gave an answer we did not expect, so nothing could be proven. "
    "Try again in a few minutes.",
    PublisherCode.UNREACHABLE: "GitHub could not be reached. Try again in a few minutes.",
}


def publisher_says(code: str) -> str:
    """A ``publisher.*`` code in plain words."""
    try:
        return PUBLISHER_SAYS[PublisherCode(code)]
    except ValueError:
        return "That did not work. Please try again."


class PublishHost(Protocol):
    """GitHub, as the publisher may use it (``core.net.github_publish.GitHubPublish`` in real use)."""

    async def look(self, token: SecretStr, repo: str) -> RepoFacts | str:
        """The repository and its default branch, or a ``publisher.*`` code."""
        ...

    async def prove(self, token: SecretStr, repo: str) -> str | None:
        """None when the key can do what is needed and no more, else a ``publisher.*`` code."""
        ...

    async def protection(self, token: SecretStr, repo: str, base: str) -> Protection:
        """What guards the default branch, as far as this key may read."""
        ...

    async def taken(self, token: SecretStr, repo: str, path: str, ref: str) -> bool | None:
        """Whether a file is already there; None when that is not clear."""
        ...

    async def trace(self, token: SecretStr, repo: str, branch: str, base: str) -> Trace | None:
        """Our own branch and its pull request; None when that cannot be told now."""
        ...

    async def make_branch(self, token: SecretStr, repo: str, branch: str, head: str) -> Step:
        """Our new branch."""
        ...

    async def add_file(  # noqa: PLR0913, PLR0917  # the key, where, what and the commit's words
        self, token: SecretStr, repo: str, branch: str, path: str, content: bytes, message: str
    ) -> Step:
        """One new file on it."""
        ...

    async def open_pull(  # noqa: PLR0913, PLR0917  # the key, where, from and to, and its words
        self, token: SecretStr, repo: str, branch: str, base: str, title: str, text: str
    ) -> Step:
        """The pull request."""
        ...


@dataclass(frozen=True)
class PublisherOutcome:
    """How a change ended: its code and plain words."""

    code: PublisherCode

    @property
    def says(self) -> str:
        """The code in plain words."""
        return PUBLISHER_SAYS[self.code]


@dataclass(frozen=True)
class PublisherView:
    """A project's publisher as its page shows it, and what this person may do. Nothing secret."""

    row: PublisherRow | None
    key_ends: datetime | None
    may_connect: bool
    may_disconnect: bool


def key_slot(tenant_id: UUID, workspace_id: UUID) -> SlotKey:
    """Where a workspace's publishing key is sealed: its own slot, never the reader's."""
    return SlotKey(tenant_id, workspace_id, CONNECTOR, TOKEN_SLOT, ENVIRONMENT)


def _digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def connect_purpose(workspace_id: UUID, repo: str, folder: str, key: SecretStr) -> str:
    """What the owner's passkey signs to connect exactly this key to this repository and folder."""
    hashed = hashlib.sha256(key.get_secret_value().encode("utf-8")).hexdigest()
    return f"step:publisher:{workspace_id}:connect:{_digest(repo, folder, hashed)}"


def folder_purpose(workspace_id: UUID, repo: str, folder: str) -> str:
    """What the owner's passkey signs to change where published files go."""
    return f"step:publisher:{workspace_id}:folder:{_digest(repo, folder)}"


class PublisherControl:
    """One tenant's publishers, one workspace at a time: connect, change the folder, disconnect."""

    def __init__(  # noqa: PLR0913  # the store, whose, and each part handed in
        self,
        db: Database,
        tenant_id: UUID,
        *,
        host: PublishHost,
        sealer: Sealer | None,
        passkeys: StepUp | None,
        clock: Callable[[], datetime],
        limiter: AttemptLimiter | None = None,
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._host = host
        self._sealer = sealer
        self._passkeys = passkeys
        self._clock = clock
        self._limiter = limiter or AttemptLimiter()
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.publishing")

    def _rows(self, workspace_id: UUID) -> Publishers:
        return Publishers(self._db.scoped(self._tenant, workspace_id))

    async def view(self, workspace_id: UUID, principal: Principal) -> PublisherView:
        """The project's publisher and what this person may do with it."""
        scope = self._db.scoped(self._tenant, workspace_id)
        row = await Publishers(scope).get()
        sealed = None
        if row is not None and row.status == "live":
            sealed = await SealedSecrets(scope).get(key_slot(self._tenant, workspace_id))
        now = self._clock()
        return PublisherView(
            row=row,
            key_ends=None if sealed is None else sealed.expires_at,
            may_connect=may_on_dashboard(principal.role, Operation.CONNECT_PUBLISHER, now),
            may_disconnect=may_on_dashboard(principal.role, Operation.DISCONNECT_PUBLISHER, now),
        )

    # ---- connect

    async def connect_options(
        self, workspace_id: UUID, *, repo: str, folder: str, key: SecretStr, principal: Principal
    ) -> dict[str, object]:
        """Options to sign connecting exactly this, if it may be tried (else ``PasskeyError`` with why)."""
        if not may_on_dashboard(principal.role, Operation.CONNECT_PUBLISHER, self._clock()):
            raise PasskeyError(PublisherCode.NOT_ALLOWED.value)
        checked = _checked(repo, folder, key)
        if isinstance(checked, PublisherCode):
            raise PasskeyError(checked.value)
        if self._passkeys is None or self._sealer is None:
            raise PasskeyError(PublisherCode.NO_VAULT.value)
        return await self._passkeys.step_up_options(connect_purpose(workspace_id, repo.strip(), checked, key))

    async def connect(  # noqa: PLR0911, PLR0913  # one return per reason; what, the signature, who
        self,
        workspace_id: UUID,
        *,
        repo: str,
        folder: str,
        key: SecretStr,
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> PublisherOutcome:
        """Connect the publisher once the owner signed it and GitHub showed what the key can do."""
        now, action = self._clock(), "publisher.connect"
        if not may_on_dashboard(principal.role, Operation.CONNECT_PUBLISHER, now):
            return await self._refused(workspace_id, action, PublisherCode.NOT_ALLOWED, principal, now)
        if credential is None:
            return PublisherOutcome(PublisherCode.NEEDS_PASSKEY)
        if not self._limiter.allow(self._tenant, now):
            return await self._refused(workspace_id, action, PublisherCode.RATE_LIMITED, principal, now)
        checked, repo = _checked(repo, folder, key), repo.strip()
        if isinstance(checked, PublisherCode):
            return await self._refused(workspace_id, action, checked, principal, now)
        if self._passkeys is None or self._sealer is None:
            return await self._refused(workspace_id, action, PublisherCode.NO_VAULT, principal, now)
        purpose = connect_purpose(workspace_id, repo, checked, key)
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        if signed is None or not self._fresh(principal, Operation.CONNECT_PUBLISHER, signed):
            return await self._refused(workspace_id, action, PublisherCode.PASSKEY_FAILED, principal, now)
        proven = await self._proven(key, repo)
        if isinstance(proven, PublisherCode):
            return await self._refused(workspace_id, action, proven, principal, now)
        facts, protection = proven
        ends = facts.key_expires_at or now + timedelta(days=DEFAULT_KEY_DAYS)
        sealed = self._sealer.seal(
            key_slot(self._tenant, workspace_id), key, expires_at=ends, access="read_write"
        )
        draft = self._draft(workspace_id, action, PublisherCode.DONE, principal, now,
                            public=facts.public, protection=protection.value)  # fmt: skip
        await self._rows(workspace_id).connect(
            repo=facts.repo, folder=checked, base=facts.base, public=facts.public, protection=protection,
            sealed=sealed, by=principal.actor, at=now, step_up_at=signed, audit=self._ledger.chained(draft),
        )  # fmt: skip
        say(self._log, "publisher_connected", workspace=str(workspace_id), actor=principal.actor,
            verdict=protection.value)  # fmt: skip
        return PublisherOutcome(PublisherCode.DONE)

    async def _proven(self, key: SecretStr, repo: str) -> tuple[RepoFacts, Protection] | PublisherCode:
        """What GitHub showed of the repository and the key, with calls that change nothing; or why not."""
        try:
            facts = await self._host.look(key, repo)
            if isinstance(facts, str):
                return PublisherCode(facts)
            missing = await self._host.prove(key, facts.repo)
            if missing is not None:
                return PublisherCode(missing)
            return facts, await self._host.protection(key, facts.repo, facts.base)
        except SourceError:
            return PublisherCode.UNREACHABLE

    # ---- the folder

    async def folder_options(
        self, workspace_id: UUID, *, folder: str, principal: Principal
    ) -> dict[str, object]:
        """Options to sign exactly this new folder (else ``PasskeyError`` with the code)."""
        found = await self._folder_change(workspace_id, folder, principal)
        if isinstance(found, PublisherCode):
            raise PasskeyError(found.value)
        if self._passkeys is None:
            raise PasskeyError(PublisherCode.NO_VAULT.value)
        return await self._passkeys.step_up_options(folder_purpose(workspace_id, *found))

    async def set_folder(
        self, workspace_id: UUID, *, folder: str, credential: dict[str, object] | None, principal: Principal
    ) -> PublisherOutcome:
        """Change where published files go, once the owner signed exactly that folder."""
        now, action = self._clock(), "publisher.folder"
        found = await self._folder_change(workspace_id, folder, principal)
        if isinstance(found, PublisherCode):
            return await self._refused(workspace_id, action, found, principal, now)
        if credential is None:
            return PublisherOutcome(PublisherCode.NEEDS_PASSKEY)
        if self._passkeys is None:
            return await self._refused(workspace_id, action, PublisherCode.NO_VAULT, principal, now)
        signed = await self._passkeys.step_up(folder_purpose(workspace_id, *found), credential, by=principal)
        if signed is None or not self._fresh(principal, Operation.CHANGE_PUBLISHER_FOLDER, signed):
            return await self._refused(workspace_id, action, PublisherCode.PASSKEY_FAILED, principal, now)
        draft = self._draft(workspace_id, action, PublisherCode.DONE, principal, now)
        changed = await self._rows(workspace_id).set_folder(
            found[1], by=principal.actor, at=now, step_up_at=signed, audit=self._ledger.chained(draft)
        )
        if not changed:  # disconnected in between
            return await self._refused(workspace_id, action, PublisherCode.NOT_CONNECTED, principal, now)
        say(self._log, "publisher_changed", workspace=str(workspace_id), actor=principal.actor, action=action)
        return PublisherOutcome(PublisherCode.DONE)

    async def _folder_change(
        self, workspace_id: UUID, folder: str, principal: Principal
    ) -> tuple[str, str] | PublisherCode:
        """The repository and the cleaned folder, or why it may not be changed to that."""
        if not may_on_dashboard(principal.role, Operation.CHANGE_PUBLISHER_FOLDER, self._clock()):
            return PublisherCode.NOT_ALLOWED
        row = await self._rows(workspace_id).get()
        if row is None or row.status != "live":
            return PublisherCode.NOT_CONNECTED
        plain = clean_folder(folder)
        return PublisherCode.BAD_FOLDER if plain is None else (row.repo, plain)

    # ---- disconnect

    async def disconnect(self, workspace_id: UUID, *, principal: Principal) -> PublisherOutcome:
        """Delete the key at once. No passkey: it only takes power away."""
        now, action = self._clock(), "publisher.disconnect"
        if not authorize(
            principal.role, Operation.DISCONNECT_PUBLISHER, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed:
            return await self._refused(workspace_id, action, PublisherCode.NOT_ALLOWED, principal, now)
        draft = self._draft(workspace_id, action, PublisherCode.DONE, principal, now)
        slot = key_slot(self._tenant, workspace_id)
        if not await self._rows(workspace_id).disconnect(
            slot, by=principal.actor, at=now, audit=self._ledger.chained(draft)
        ):
            return await self._refused(workspace_id, action, PublisherCode.NOT_CONNECTED, principal, now)
        say(self._log, "publisher_changed", workspace=str(workspace_id), actor=principal.actor, action=action)
        return PublisherOutcome(PublisherCode.DONE)

    # ---- what is written down

    def _fresh(self, principal: Principal, operation: Operation, signed: datetime) -> bool:
        """Whether the signature itself is fresh now (judged no earlier than it was made)."""
        return authorize(
            principal.role, operation, Channel.DASHBOARD, step_up_at=signed, now=max(self._clock(), signed)
        ).allowed

    async def _refused(
        self, workspace_id: UUID, action: str, code: PublisherCode, principal: Principal, now: datetime
    ) -> PublisherOutcome:
        await self._ledger.record(self._draft(workspace_id, action, code, principal, now))
        say(self._log, "publisher_refused", workspace=str(workspace_id), actor=principal.actor, action=action,
            code=code.value)  # fmt: skip
        return PublisherOutcome(code)

    @staticmethod
    def _draft(  # each is a separate audit field
        workspace_id: UUID,
        action: str,
        code: PublisherCode,
        principal: Principal,
        now: datetime,
        **details: str | bool,
    ) -> AuditDraft:
        done = code is PublisherCode.DONE
        return AuditDraft(
            at=now,
            actor=principal.actor,
            action=action,
            outcome=AuditOutcome.ALLOW if done else AuditOutcome.DENY,
            reason_code=code.value,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=f"connector:{CONNECTOR}",
            details={"code": code.value, **details},
        )


def _checked(repo: str, folder: str, key: SecretStr) -> str | PublisherCode:
    """The cleaned folder when all three are usable, else why not. Checked before anything is sent."""
    name = repo.strip()
    if not _REPO.fullmatch(name) or set(name.partition("/")[2]) == {"."}:
        return PublisherCode.BAD_REPO
    plain = clean_folder(folder)
    if plain is None:
        return PublisherCode.BAD_FOLDER
    raw = key.get_secret_value()
    if CLASSIC_KEY.match(raw):
        return PublisherCode.CLASSIC_KEY
    return plain if KEY_PATTERN.fullmatch(raw) else PublisherCode.BAD_KEY


__all__ = [
    "PUBLISHER_SAYS",
    "PublishHost",
    "PublisherCode",
    "PublisherControl",
    "PublisherOutcome",
    "PublisherView",
    "connect_purpose",
    "folder_purpose",
    "key_slot",
    "publisher_says",
]
