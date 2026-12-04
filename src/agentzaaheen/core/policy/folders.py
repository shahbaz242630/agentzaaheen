"""Connecting folders on the laptop to a workspace, with Windows Hello (ADR-040, ADR-SEC-012, F18 slice 1b).

The Chairman picks a folder for a workspace, changes its setting, unblocks one
file, or removes it. Each change that gives more access is signed with Windows
Hello for **exactly** that change: the purpose names the workspace or folder and
a hash of the path or file name, so a signature fits nothing else. Removing a
folder gives less access, so it needs no signature.

This module never touches a file (the Folder Bridge does, from the API's folder
routes and the laptop's index job). It keeps the rows, checks the signature and
audits each change. Audit records and log lines carry the folder's short id and
our own codes only, never a path or a file name: a file name is audited as a hash.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, FolderRow, LeftLaptop, LeftRow, LocalFolders, WorkspaceRow
from agentzaaheen.core.store.folders import FolderSettingName

CHAIRMAN = "user:chairman"
# The built settings (ADR-040); the database agrees. Cloud comes with its own slice.
SETTINGS: frozenset[str] = frozenset({"off", "local_only", "our_server"})


class FolderVerdict(StrEnum):
    """What happened to one change. Safe to log, audit and show."""

    DONE = "folders.done"
    NEEDS_PASSKEY = "folders.needs_passkey"  # sign this exact change with Windows Hello
    PASSKEY_FAILED = "folders.passkey_failed"
    NO_SUCH_FOLDER = "folders.no_such_folder"
    ALREADY_PICKED = "folders.already_picked"
    MODE_NOT_BUILT = "bridge.mode_not_built"  # Cloud comes with its own slice


class StepUps(Protocol):
    """The Windows Hello checks this needs (``PasskeyApprovals`` in real use)."""

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        """Options for Windows Hello to sign exactly ``purpose``."""
        ...

    async def step_up(self, purpose: str, answer: dict[str, object]) -> datetime | None:
        """The time of a good signature for exactly ``purpose``, or ``None``."""
        ...


def digest(text: str) -> str:
    """The first 16 hex characters of the text's SHA-256: names a path or file without showing it."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def pick_purpose(workspace: WorkspaceRow, path: str, setting: str) -> str:
    """The signature's purpose for picking ``path`` (its real path) for ``workspace`` with ``setting``."""
    return f"step:folder-pick:{workspace.workspace_id}:{digest(path)}:{setting}"


def setting_purpose(folder_id: UUID, setting: str) -> str:
    """The signature's purpose for changing a folder's setting to ``setting``."""
    return f"step:folder-setting:{folder_id}:{setting}"


def unblock_purpose(folder_id: UUID, name: str) -> str:
    """The signature's purpose for unblocking the one file ``name`` (its long name) in a folder."""
    return f"step:folder-unblock:{folder_id}:{digest(name)}"


class FolderControl:
    """A tenant's laptop folders, one workspace at a time. Acts as the Chairman (the laptop's dashboard)."""

    def __init__(self, db: Database, tenant: UUID, passkeys: StepUps, clock: Callable[[], datetime]) -> None:
        self._db = db
        self._tenant = tenant
        self._passkeys = passkeys
        self._clock = clock
        self._ledger = Ledger(db, tenant)
        self._log = get_logger("agentzaaheen.folders")

    def rows(self, workspace: WorkspaceRow) -> LocalFolders:
        """The workspace's folder rows (its door: the workspace comes from the server's own list)."""
        return LocalFolders(self._db.scoped(self._tenant, workspace.workspace_id))

    async def folders(self, workspace: WorkspaceRow) -> list[FolderRow]:
        """The workspace's picked folders."""
        return await self.rows(workspace).all()

    async def folder(self, workspace: WorkspaceRow, folder_id: UUID) -> FolderRow | None:
        """One of the workspace's folders, or ``None``."""
        return await self.rows(workspace).get(folder_id)

    def left_rows(self, workspace: WorkspaceRow) -> LeftLaptop:
        """The workspace's What left this laptop record (append-only)."""
        return LeftLaptop(self._db.scoped(self._tenant, workspace.workspace_id))

    async def left(self, workspace: WorkspaceRow) -> list[LeftRow]:
        """What about the workspace's folders left the laptop, newest first."""
        return await self.left_rows(workspace).newest()

    async def options(self, purpose: str) -> dict[str, object]:
        """Windows Hello options for exactly ``purpose``."""
        return await self._passkeys.step_up_options(purpose)

    async def _signed(self, purpose: str, credential: dict[str, Any] | None) -> datetime | FolderVerdict:
        if credential is None:
            return FolderVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(purpose, credential)
        return FolderVerdict.PASSKEY_FAILED if signed is None else signed

    async def pick(
        self, workspace: WorkspaceRow, path: str, setting: str, credential: dict[str, Any] | None
    ) -> tuple[FolderVerdict, FolderRow | None]:
        """Connect the folder at ``path`` (its real path, checked by the bridge) to ``workspace``."""
        if setting not in SETTINGS:
            return FolderVerdict.MODE_NOT_BUILT, None
        signed = await self._signed(pick_purpose(workspace, path, setting), credential)
        if isinstance(signed, FolderVerdict):
            await self._failed(workspace, "folder.pick", signed, None)
            return signed, None
        folder_id = uuid4()
        short = folder_id.hex[:8]
        rows = self.rows(workspace)
        kept = await rows.add(
            folder_id,
            short_id=short,
            path=path,
            setting=_setting(setting),
            at=self._clock(),
            signed_at=signed,
        )
        if not kept:
            return FolderVerdict.ALREADY_PICKED, None
        say(self._log, "folder_picked", workspace=workspace.slug, folder=short, setting=setting)
        await self._audit(workspace, "folder.picked", short, signed, {"setting": setting})
        return FolderVerdict.DONE, await rows.get(folder_id)

    async def set_setting(
        self, workspace: WorkspaceRow, folder_id: UUID, setting: str, credential: dict[str, Any] | None
    ) -> FolderVerdict:
        """Change a folder's setting (Off needs no signature: it gives less access)."""
        if setting not in SETTINGS:
            return FolderVerdict.MODE_NOT_BUILT
        found = await self.folder(workspace, folder_id)
        if found is None:
            return FolderVerdict.NO_SUCH_FOLDER
        if setting == "off":
            signed: datetime | FolderVerdict = self._clock()
        else:
            signed = await self._signed(setting_purpose(folder_id, setting), credential)
        if isinstance(signed, FolderVerdict):
            await self._failed(workspace, "folder.setting", signed, found.short_id)
            return signed
        if not await self.rows(workspace).set_setting(
            folder_id, _setting(setting), at=self._clock(), signed_at=signed
        ):  # pragma: no cover  # removed between the read above and this write
            return FolderVerdict.NO_SUCH_FOLDER
        say(
            self._log,
            "folder_setting_changed",
            workspace=workspace.slug,
            folder=found.short_id,
            setting=setting,
        )
        await self._audit(workspace, "folder.setting_changed", found.short_id, signed, {"setting": setting})
        return FolderVerdict.DONE

    async def unblock(
        self, workspace: WorkspaceRow, folder_id: UUID, name: str, credential: dict[str, Any] | None
    ) -> FolderVerdict:
        """Unblock one file, by its long name (the API has checked with the bridge that it is a file)."""
        found = await self.folder(workspace, folder_id)
        if found is None:
            return FolderVerdict.NO_SUCH_FOLDER
        signed = await self._signed(unblock_purpose(folder_id, name), credential)
        if isinstance(signed, FolderVerdict):
            await self._failed(workspace, "folder.unblock", signed, found.short_id)
            return signed
        await self.rows(workspace).unblock(folder_id, name, signed_at=signed)
        say(self._log, "folder_unblocked", workspace=workspace.slug, folder=found.short_id)
        await self._audit(workspace, "folder.unblocked", found.short_id, signed, {"name_hash": digest(name)})
        return FolderVerdict.DONE

    async def remove(self, workspace: WorkspaceRow, folder_id: UUID) -> FolderVerdict:
        """Forget a folder, its words and its unblocked files (less access: no signature)."""
        found = await self.folder(workspace, folder_id)
        if found is None or not await self.rows(workspace).remove(folder_id):
            return FolderVerdict.NO_SUCH_FOLDER
        say(self._log, "folder_removed", workspace=workspace.slug, folder=found.short_id)
        await self._audit(workspace, "folder.removed", found.short_id, None, {})
        return FolderVerdict.DONE

    async def _failed(
        self, workspace: WorkspaceRow, action: str, verdict: FolderVerdict, short: str | None
    ) -> None:
        if verdict is FolderVerdict.PASSKEY_FAILED:
            await self._audit(workspace, f"{action}_refused", short, None, {}, refused=verdict.value)

    async def _audit(  # noqa: PLR0913  # what, which folder, the signature, the details, and if refused
        self,
        workspace: WorkspaceRow,
        action: str,
        short: str | None,
        signed: datetime | None,
        details: dict[str, Any],
        *,
        refused: str | None = None,
    ) -> None:
        await self._ledger.record(
            AuditDraft(
                at=self._clock(),
                actor=CHAIRMAN,
                action=action,
                outcome=AuditOutcome.DENY if refused else AuditOutcome.ALLOW,
                reason_code=refused or FolderVerdict.DONE.value,
                correlation_id=uuid4(),
                project_id=workspace.workspace_id,
                target_ref=f"folder:{short}" if short else None,
                details={**details, "signed": signed is not None},
            )
        )


def _setting(setting: str) -> FolderSettingName:
    if setting == "our_server":
        return "our_server"
    return "local_only" if setting == "local_only" else "off"
