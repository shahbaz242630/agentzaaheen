"""A workspace's laptop folders: pick, set, unblock, browse, read, search (ADR-040, ADR-SEC-012, F18 1b).

Only these routes (and the laptop's index job) use the Folder Bridge. On our
server there are no folders (``--folders`` is the laptop's): every route says
``folders.not_here``. In **Local only** nothing a route returns leaves the
laptop: the page that asks is the laptop's own dashboard on 127.0.0.1.

- ``GET  /api/workspaces/{slug}/folders``: the picked folders, their setting and counts.
- ``POST .../folders`` (+ ``/options``): pick a folder, signed with Windows Hello.
- ``POST .../folders/{id}/setting`` (+ ``/options``): Off (no signature) or Local only (signed).
- ``POST .../folders/{id}/unblock`` (+ ``/options``): unblock one **file** (never a folder), signed.
- ``DELETE .../folders/{id}``: disconnect it (its words are deleted; the folder itself is untouched).
- ``GET .../folders/{id}/list?path=``, ``/read?path=``, ``/search?q=``: through the bridge, logged.
- ``GET .../left-laptop``: what about this workspace's folders left the laptop (append-only record).

A refusal from the bridge comes back as 422 with its code (``bridge.*``); the page says it in words.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.bridge import (
    MAX_PATH_CHARS,
    SENTENCES,
    BridgeCode,
    DenyList,
    FolderRoot,
    FolderSetting,
    Refusal,
    list_dir,
    query_words,
    read_text,
    setting_refusal,
    system_places,
)
from agentzaaheen.core.policy import ModelHost
from agentzaaheen.core.policy.folders import (
    FolderControl,
    FolderVerdict,
    pick_purpose,
    setting_purpose,
    unblock_purpose,
)
from agentzaaheen.core.policy.model_trust import tied
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import FolderRow, StoreError, WorkspaceRow

MAX_HITS = 50
MAX_HIT_CHARS = 200
Setting = Literal["off", "local_only", "our_server", "cloud"]
_STATUS_CODES = {
    FolderVerdict.DONE: 200,
    FolderVerdict.NEEDS_PASSKEY: 409,
    FolderVerdict.PASSKEY_FAILED: 403,
    FolderVerdict.NO_SUCH_FOLDER: 404,
    FolderVerdict.ALREADY_PICKED: 409,
    FolderVerdict.MODE_NOT_BUILT: 422,
}


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FolderOut(_View):
    """One picked folder, for the laptop's own page (its path never leaves the laptop)."""

    id: UUID
    short_id: str
    path: str
    setting: Literal["off", "local_only", "our_server"]
    added_at: AwareDatetime
    status: dict[str, Any] | None
    indexed_at: AwareDatetime | None
    # Our server, but approved for another model host than the chat's as it is now: nothing is sent until
    # it is approved again (ADR-046 slice 4).
    paused: bool = False


class FoldersOut(_View):
    """The workspace's folders. ``here``: folders can be picked here (the laptop; never our server)."""

    here: bool
    folders: tuple[FolderOut, ...]


class PickIn(_View):
    path: str = Field(min_length=1, max_length=MAX_PATH_CHARS)
    setting: Setting = "local_only"


class SignedPickIn(PickIn):
    credential: dict[str, Any] | None = None


class SettingIn(_View):
    setting: Setting


class SignedSettingIn(SettingIn):
    credential: dict[str, Any] | None = None


class UnblockIn(_View):
    name: str = Field(min_length=1, max_length=MAX_PATH_CHARS)


class SignedUnblockIn(UnblockIn):
    credential: dict[str, Any] | None = None


class EntryOut(_View):
    name: str
    kind: Literal["file", "folder", "link_not_followed", "other"]
    size: int | None
    refused: str | None
    why: str | None


class ListingOut(_View):
    folder: str
    entries: tuple[EntryOut, ...]
    cut: bool


class TextOut(_View):
    name: str
    text: str
    cut: bool


class HitOut(_View):
    name: str
    line: int
    text: str


class SearchOut(_View):
    hits: tuple[HitOut, ...]
    cut: bool


class LeftOut(_View):
    folder_short_id: str
    kind: str
    destination: str
    why: str
    approved_by: str
    scan: str
    at: AwareDatetime


class LeftLaptopOut(_View):
    """What left this laptop about the workspace's folders, newest first (in Local only: nothing)."""

    here: bool
    records: tuple[LeftOut, ...]


class RefusedError(Exception):
    """A bridge refusal, answered as 422 with its code."""

    def __init__(self, code: BridgeCode) -> None:
        super().__init__(code.value)
        self.code = code


class LaptopFolders:
    """The folder routes' work: the bridge for the files, :class:`FolderControl` for the rows."""

    def __init__(
        self,
        control: Callable[[], Awaitable[FolderControl]],
        *,
        home: Path,
        env: Mapping[str, str],
        private_host: Callable[[], Awaitable[ModelHost | None]] | None = None,
    ) -> None:
        self._control = control
        self._private_host = private_host  # the chat's host if customer data may go to it now (ADR-046)
        self._home = home
        self._places = system_places(env, home)
        self._log = get_logger("agentzaaheen.folders")

    def _root(self, raw: str) -> FolderRoot:
        found = FolderRoot.pick(raw, home=self._home, refused=self._places)
        if isinstance(found, Refusal):
            raise RefusedError(found.code)
        return found

    def _signed_root(self, found: FolderRow) -> FolderRoot:
        """The folder as signed for: its path must still lead to the same real folder, never a new one."""
        root = self._root(found.path)
        if os.path.normcase(root.path) != os.path.normcase(found.path):
            raise RefusedError(BridgeCode.FOLDER_MOVED)
        return root

    async def _folder(self, workspace: WorkspaceRow, folder_id: UUID) -> tuple[FolderControl, FolderRow]:
        control = await self._control()
        found = await control.folder(workspace, folder_id)
        if found is None:
            raise HTTPException(status_code=404, detail=FolderVerdict.NO_SUCH_FOLDER.value)
        return control, found

    async def _open(
        self, workspace: WorkspaceRow, folder_id: UUID
    ) -> tuple[FolderControl, FolderRow, FolderRoot, DenyList]:
        control, found = await self._folder(workspace, folder_id)
        if found.setting == "off":
            raise HTTPException(status_code=409, detail="folders.off")
        root = await asyncio.to_thread(self._signed_root, found)  # it may have moved or been replaced since
        unblocked = await control.rows(workspace).unblocked(folder_id)
        return control, found, root, DenyList(unblocked=unblocked)

    async def listed(self, workspace: WorkspaceRow) -> FoldersOut:
        """The workspace's picked folders, with their setting and counts."""
        control = await self._control()
        folders = await control.folders(workspace)
        host = await self._host_now(folders)
        return FoldersOut(here=True, folders=tuple(_out(f, paused=self._paused(f, host)) for f in folders))

    async def _host_now(self, folders: list[FolderRow]) -> ModelHost | None:
        """The chat's private host now, asked only when an Our server folder could need it."""
        if self._private_host is None or not any(f.setting == "our_server" for f in folders):
            return None
        return await self._private_host()

    def _paused(self, folder: FolderRow, host: ModelHost | None) -> bool:
        """An Our server folder whose approval is not for the chat's host as it is now (ADR-046 slice 4)."""
        return (
            self._private_host is not None and folder.setting == "our_server" and not tied(folder.tie, host)
        )

    async def pick_options(self, workspace: WorkspaceRow, picked: PickIn) -> dict[str, object]:
        """Windows Hello options to sign picking exactly this folder with this setting."""
        _built(picked.setting)
        root = await asyncio.to_thread(self._root, picked.path)
        return await (await self._control()).options(pick_purpose(workspace, root.path, picked.setting))

    async def pick(self, workspace: WorkspaceRow, picked: SignedPickIn) -> FolderOut:
        """Pick the folder, once its signature holds."""
        _built(picked.setting)
        root = await asyncio.to_thread(self._root, picked.path)
        verdict, row = await (await self._control()).pick(
            workspace, root.path, picked.setting, picked.credential, principal=acting()
        )
        _answer(verdict)
        if row is None:  # pragma: no cover  # DONE always comes with the row
            raise HTTPException(status_code=404, detail=FolderVerdict.NO_SUCH_FOLDER.value)
        return _out(row, paused=self._paused(row, await self._host_now([row])))

    async def setting_options(
        self, workspace: WorkspaceRow, folder_id: UUID, change: SettingIn
    ) -> dict[str, object]:
        """Windows Hello options to sign this exact setting for this folder."""
        _built(change.setting)
        control, _found = await self._folder(workspace, folder_id)
        return await control.options(setting_purpose(folder_id, change.setting))

    async def set_setting(
        self, workspace: WorkspaceRow, folder_id: UUID, change: SignedSettingIn
    ) -> FoldersOut:
        """Change the folder's setting (Off needs no signature)."""
        _built(change.setting)
        control = await self._control()
        _answer(
            await control.set_setting(
                workspace, folder_id, change.setting, change.credential, principal=acting()
            )
        )
        return await self.listed(workspace)

    async def _file_name(
        self, workspace: WorkspaceRow, folder_id: UUID, name: str
    ) -> tuple[FolderControl, str]:
        """The long name of one **file** in the folder (a folder can never be unblocked)."""
        control, found = await self._folder(workspace, folder_id)
        root = await asyncio.to_thread(self._signed_root, found)
        real = await asyncio.to_thread(root.resolve, name)
        if isinstance(real, Refusal):
            raise RefusedError(real.code)
        if not await asyncio.to_thread(os.path.isfile, real):
            raise RefusedError(BridgeCode.NOT_A_FILE)
        return control, root.relative_name(real)

    async def unblock_options(
        self, workspace: WorkspaceRow, folder_id: UUID, wanted: UnblockIn
    ) -> dict[str, object]:
        """Windows Hello options to sign unblocking exactly this file."""
        control, name = await self._file_name(workspace, folder_id, wanted.name)
        return await control.options(unblock_purpose(folder_id, name))

    async def unblock(self, workspace: WorkspaceRow, folder_id: UUID, wanted: SignedUnblockIn) -> FoldersOut:
        """Unblock one file, once its signature holds."""
        control, name = await self._file_name(workspace, folder_id, wanted.name)
        _answer(await control.unblock(workspace, folder_id, name, wanted.credential, principal=acting()))
        return await self.listed(workspace)

    async def remove(self, workspace: WorkspaceRow, folder_id: UUID) -> FoldersOut:
        """Disconnect the folder (no signature: it gives less access)."""
        _answer(await (await self._control()).remove(workspace, folder_id, principal=acting()))
        return await self.listed(workspace)

    def _said(self, workspace: WorkspaceRow, found: FolderRow, action: str, refusal: Refusal | None) -> None:
        if refusal is None:
            say(self._log, "folder_read", workspace=workspace.slug, folder=found.short_id, action=action)
        else:
            say(
                self._log,
                "folder_refused",
                workspace=workspace.slug,
                folder=found.short_id,
                action=action,
                code=refusal.code.value,
            )

    async def browse(self, workspace: WorkspaceRow, folder_id: UUID, path: str) -> ListingOut:
        """A folder's entries through the bridge (logged; blocked entries say why)."""
        _control, found, root, deny = await self._open(workspace, folder_id)
        listing = await asyncio.to_thread(list_dir, root, path, deny)
        self._said(workspace, found, "list", listing if isinstance(listing, Refusal) else None)
        if isinstance(listing, Refusal):
            raise RefusedError(listing.code)
        return ListingOut(
            folder=listing.folder,
            entries=tuple(
                EntryOut(
                    name=e.name,
                    kind=e.kind.value,
                    size=e.size,
                    refused=None if e.refused is None else e.refused.value,
                    why=None if e.refused is None else SENTENCES[e.refused],
                )
                for e in listing.entries
            ),
            cut=listing.cut,
        )

    async def read(self, workspace: WorkspaceRow, folder_id: UUID, path: str) -> TextOut:
        """A file's text through the bridge (logged)."""
        _control, found, root, deny = await self._open(workspace, folder_id)
        read = await asyncio.to_thread(read_text, root, path, deny)
        self._said(workspace, found, "read", read if isinstance(read, Refusal) else None)
        if isinstance(read, Refusal):
            raise RefusedError(read.code)
        return TextOut(name=read.name, text=read.text, cut=read.cut)

    async def search(self, workspace: WorkspaceRow, folder_id: UUID, query: str) -> SearchOut:
        """Files holding every word (from the index), then their lines read again through the bridge."""
        words = query_words(query)
        if isinstance(words, Refusal):
            raise RefusedError(words.code)
        control, found, root, deny = await self._open(workspace, folder_id)
        names = await control.rows(workspace).search(folder_id, words)
        hits = await asyncio.to_thread(_lines, root, deny, names, words)
        self._said(workspace, found, "search", None)
        return SearchOut(hits=tuple(hits[:MAX_HITS]), cut=len(hits) > MAX_HITS)

    async def left(self, workspace: WorkspaceRow) -> LeftLaptopOut:
        """What about the workspace's folders left the laptop, each approval shown under the person's name.

        Old rows keep ``user:chairman`` for good; it shows as the owner's name, like ``user:<uuid>`` rows.
        """
        control = await self._control()
        rows = await control.left(workspace)
        names = await control.names() if rows else {}
        return LeftLaptopOut(
            here=True,
            records=tuple(
                LeftOut(
                    folder_short_id=r.folder_short_id,
                    kind=r.kind,
                    destination=r.destination,
                    why=r.why,
                    approved_by=names.get(r.approved_by, r.approved_by),
                    scan=r.scan,
                    at=r.at,
                )
                for r in rows
            ),
        )


def _lines(root: FolderRoot, deny: DenyList, names: list[str], words: tuple[str, ...]) -> list[HitOut]:
    """The lines holding every word, each file read again through the bridge (so blocked ones never show)."""
    hits: list[HitOut] = []
    for name in names:
        read = read_text(root, name, deny)
        if isinstance(read, Refusal):
            continue  # blocked, changed or gone since it was indexed: never shown
        for number, line in enumerate(read.text.splitlines(), start=1):
            folded = line.casefold()
            if all(w in folded for w in words):
                hits.append(HitOut(name=read.name, line=number, text=line.strip()[:MAX_HIT_CHARS]))
                if len(hits) > MAX_HITS:
                    return hits
    return hits


def _built(setting: str) -> None:
    refusal = setting_refusal(FolderSetting(setting))
    if refusal is not None:
        raise RefusedError(refusal.code)


def _answer(verdict: FolderVerdict) -> None:
    if verdict is not FolderVerdict.DONE:
        raise HTTPException(status_code=_STATUS_CODES[verdict], detail=verdict.value)


def _out(row: FolderRow, *, paused: bool = False) -> FolderOut:
    return FolderOut(
        id=row.id,
        short_id=row.short_id,
        path=row.path,
        setting=row.setting,
        added_at=row.added_at,
        status=row.status,
        indexed_at=row.indexed_at,
        paused=paused,
    )


def folder_routes(app: FastAPI, folders: LaptopFolders | None, refuse_foreign: Callable[..., Any]) -> None:
    """The routes for a workspace's laptop folders and the "What left this laptop" record."""

    def ready() -> LaptopFolders:
        if folders is None:
            raise HTTPException(status_code=404, detail="folders.not_here")
        return folders

    async def done[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except RefusedError as exc:
            raise HTTPException(status_code=422, detail=exc.code.value) from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None
        except StoreError:
            raise HTTPException(status_code=503, detail="folders.store_unavailable") from None

    base = "/api/workspaces/{slug}/folders"
    guard = [Depends(refuse_foreign)]

    @app.get(base)
    async def listed(workspace: InWorkspace) -> FoldersOut:
        if folders is None:
            return FoldersOut(here=False, folders=())
        return await done(folders.listed(workspace))

    @app.post(base + "/options", dependencies=guard)
    async def pick_options(workspace: InWorkspace, picked: PickIn) -> StepUpOptions:
        return StepUpOptions(options=await done(ready().pick_options(workspace, picked)))

    @app.post(base, dependencies=guard)
    async def pick(workspace: InWorkspace, picked: SignedPickIn) -> FolderOut:
        return await done(ready().pick(workspace, picked))

    @app.post(base + "/{folder_id}/setting/options", dependencies=guard)
    async def setting_options(workspace: InWorkspace, folder_id: UUID, change: SettingIn) -> StepUpOptions:
        """Windows Hello options to sign this exact setting for this folder."""
        return StepUpOptions(options=await done(ready().setting_options(workspace, folder_id, change)))

    @app.post(base + "/{folder_id}/setting", dependencies=guard)
    async def set_setting(workspace: InWorkspace, folder_id: UUID, change: SignedSettingIn) -> FoldersOut:
        """Change the folder's setting (Off needs no signature)."""
        return await done(ready().set_setting(workspace, folder_id, change))

    @app.post(base + "/{folder_id}/unblock/options", dependencies=guard)
    async def unblock_options(workspace: InWorkspace, folder_id: UUID, wanted: UnblockIn) -> StepUpOptions:
        """Windows Hello options to sign unblocking exactly this file."""
        return StepUpOptions(options=await done(ready().unblock_options(workspace, folder_id, wanted)))

    @app.post(base + "/{folder_id}/unblock", dependencies=guard)
    async def unblock(workspace: InWorkspace, folder_id: UUID, wanted: SignedUnblockIn) -> FoldersOut:
        """Unblock one file, once its signature holds."""
        return await done(ready().unblock(workspace, folder_id, wanted))

    @app.delete(base + "/{folder_id}", dependencies=guard)
    async def remove(workspace: InWorkspace, folder_id: UUID) -> FoldersOut:
        return await done(ready().remove(workspace, folder_id))

    @app.get(base + "/{folder_id}/list")
    async def browse(
        workspace: InWorkspace, folder_id: UUID, path: str = Query(default="", max_length=MAX_PATH_CHARS)
    ) -> ListingOut:
        return await done(ready().browse(workspace, folder_id, path))

    @app.get(base + "/{folder_id}/read")
    async def read(
        workspace: InWorkspace, folder_id: UUID, path: str = Query(min_length=1, max_length=MAX_PATH_CHARS)
    ) -> TextOut:
        return await done(ready().read(workspace, folder_id, path))

    @app.get(base + "/{folder_id}/search")
    async def search(
        workspace: InWorkspace, folder_id: UUID, q: str = Query(min_length=1, max_length=420)
    ) -> SearchOut:
        return await done(ready().search(workspace, folder_id, q))

    @app.get("/api/workspaces/{slug}/left-laptop")
    async def left(workspace: InWorkspace) -> LeftLaptopOut:
        if folders is None:
            return LeftLaptopOut(here=False, records=())
        return await done(folders.left(workspace))


__all__ = ["LaptopFolders", "folder_routes"]
