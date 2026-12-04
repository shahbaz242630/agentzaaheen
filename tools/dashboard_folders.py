"""The laptop's folder index: each Local only folder's words, every 15 minutes (F18 slice 1b, ADR-SEC-012).

While the laptop dashboard runs with ``--folders``, :class:`FolderIndex` reads
each picked folder of each active workspace **through the Folder Bridge only**
(never following a link, never a blocked or secret file) and keeps each
readable file's words in the laptop's database, with the folder's status in
counts. A folder set to Off keeps no words. A folder that moved or cannot be
read is marked "not ready" and keeps no words. Nothing here leaves the laptop:
our server never runs this (it has no ``--folders``).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path

from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.bridge import (
    BridgeCode,
    DenyList,
    FolderRoot,
    FolderSetting,
    FolderState,
    FolderStatus,
    Refusal,
    WalkTally,
    system_places,
    walk_for_index,
)
from agentzaaheen.core.policy.folders import FolderControl
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import FolderRow, IndexedFile, LocalFolders, StoreError, WorkspaceRow

INDEX_EVERY_S = 15 * 60.0
MAX_WORDS_CHARS = 100_000  # one file's distinct words, kept for search
MAX_TOTAL_CHARS = 32_000_000  # one folder's words in all: more is cut (the status says so)
_WORD = re.compile(r"\w+")


def words_of(text: str) -> str:
    """A file's distinct words, lower case, sorted: enough to find it, far smaller than its text."""
    return " ".join(sorted({w.casefold() for w in _WORD.findall(text)}))[:MAX_WORDS_CHARS]


def walk(root: FolderRoot, deny: DenyList) -> tuple[list[IndexedFile], WalkTally]:
    """Every readable file's words under ``root``, through the bridge, and what was not read."""
    tally = WalkTally()
    files: list[IndexedFile] = []
    total = 0
    for found in walk_for_index(root, deny, tally):
        words = words_of(found.text)
        total += len(words)
        if total > MAX_TOTAL_CHARS:
            tally.cut = True
            break
        files.append(IndexedFile(name=found.name, text=words, size=len(found.text.encode("utf-8"))))
    return files, tally


class FolderIndex:
    """Keeps each picked folder's words up to date, on the laptop only."""

    def __init__(  # noqa: PLR0913  # where folders are kept, the workspaces, the laptop, the clock
        self,
        control: Callable[[], Awaitable[FolderControl]],
        directory: WorkspaceDirectory,
        *,
        home: Path,
        env: Mapping[str, str],
        clock: Callable[[], datetime],
        every_s: float = INDEX_EVERY_S,
    ) -> None:
        self._control = control
        self._directory = directory
        self._home = home
        self._places = system_places(env, home)
        self._clock = clock
        self._every_s = every_s
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.folders")

    async def index_all(self) -> int:
        """One pass over every workspace's folders; how many were read. A failure is logged, never raised."""
        try:
            control = await self._control()
        except StoreError as exc:
            say(self._log, "folder_index_failed", workspace="all", folder="00000000", code=exc.code.value)
            return 0
        done = 0
        for workspace in self._directory.all():
            try:
                folders = await control.folders(workspace)
            except StoreError as exc:
                say(self._log, "folder_index_failed", workspace=workspace.slug, folder="00000000",
                    code=exc.code.value)  # fmt: skip
                continue
            for folder in folders:
                done += await self.index(control, workspace, folder)
        return done

    async def index(self, control: FolderControl, workspace: WorkspaceRow, folder: FolderRow) -> int:
        """Read one folder's words (1), or keep none for one set to Off or not readable (0)."""
        rows = control.rows(workspace)
        setting = FolderSetting(folder.setting)
        try:
            if setting is FolderSetting.OFF:
                await rows.replace_index(folder.id, [], _status(FolderState.OFF, setting), at=self._clock())
                return 0
            root = await asyncio.to_thread(
                FolderRoot.pick, folder.path, home=self._home, refused=self._places
            )
            if not isinstance(root, Refusal) and _moved(root, folder):
                root = Refusal(BridgeCode.FOLDER_MOVED)
            if isinstance(root, Refusal):
                say(self._log, "folder_index_failed", workspace=workspace.slug, folder=folder.short_id,
                    code=root.code.value)  # fmt: skip
                await rows.replace_index(
                    folder.id, [], _status(FolderState.NOT_READY, setting), at=self._clock()
                )
                return 0
            deny = DenyList(unblocked=await rows.unblocked(folder.id))
            files, tally = await asyncio.to_thread(walk, root, deny)
            status = FolderStatus.from_tally(setting, tally)
            await rows.replace_index(folder.id, files, status.model_dump(mode="json"), at=self._clock())
        except StoreError as exc:
            say(self._log, "folder_index_failed", workspace=workspace.slug, folder=folder.short_id,
                code=exc.code.value)  # fmt: skip
            return 0
        except Exception as exc:  # noqa: BLE001  # one folder's surprise must never stop every folder's index
            say(self._log, "folder_index_failed", workspace=workspace.slug, folder=folder.short_id,
                code=f"folders.crashed.{type(exc).__name__.lower()}"[:60])  # fmt: skip
            await self._not_ready(rows, folder, setting)
            return 0
        skipped = tally.blocked + tally.too_big + tally.binary + tally.online_only + tally.unreadable
        say(self._log, "folder_indexed", workspace=workspace.slug, folder=folder.short_id,
            entries=tally.indexed, skipped=skipped)  # fmt: skip
        return 1

    async def _not_ready(self, rows: LocalFolders, folder: FolderRow, setting: FolderSetting) -> None:
        with contextlib.suppress(StoreError):
            await rows.replace_index(folder.id, [], _status(FolderState.NOT_READY, setting), at=self._clock())

    async def start(self) -> None:
        """Start the passes (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop the passes."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        while True:
            await self.index_all()
            await asyncio.sleep(self._every_s)


def _moved(root: FolderRoot, folder: FolderRow) -> bool:
    """Whether the folder's path now leads to another real folder than the one signed for."""
    return os.path.normcase(root.path) != os.path.normcase(folder.path)


def _status(state: FolderState, setting: FolderSetting) -> dict[str, object]:
    return FolderStatus(state=state, setting=setting).model_dump(mode="json")
