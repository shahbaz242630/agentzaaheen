"""What a project's fact sheet says about its code, read with the project's own GitHub key (31 Dec 2026).

The key and repository come from the one GitHub rule (``GitHubKeys``, G25), looked up at each read and
never kept. That rule answers "nothing to read with" both when GitHub is not connected and when the
vault could not be opened just then. A sheet must not mix those up, so the project's own connection is
asked too: only a project with no GitHub connection is told that no code is connected.

A look costs three small calls while nothing was pushed. Everything else is read only when the main
branch moved since the last look.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

import httpx

from agentzaaheen.core.api.fact_changes import (
    Changes,
    Checkpoint,
    changes_unread,
    no_code,
    seen_again,
    what_changed,
)
from agentzaaheen.core.api.fact_standing import Link
from agentzaaheen.core.net import JsonClient
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.sdk.code_review import OpenPulls
from agentzaaheen.core.sdk.fact_sheet import Fact, FactSheet, SheetReason
from agentzaaheen.core.store import StoreError, WorkspaceRow
from agentzaaheen.plugins.connectors.github import GitHubChanges
from tools.dashboard_adding import with_github
from tools.dashboard_github_keys import CONNECTOR, READABLE, GitHubKeys, GitHubRead
from tools.dashboard_profile import Repos

UNREADABLE = "source.unavailable"
STOPPED = "Reading was stopped: the key can now change things, so the owner must give a new read-only one."


@dataclass(frozen=True)
class Before:
    """What is known from earlier: the last good check of an earlier day, and today's sheet so far."""

    base: Checkpoint | None = None
    today: Checkpoint | None = None
    sheet: FactSheet | None = None

    @property
    def seen(self) -> tuple[Fact, ...]:
        """Today's facts so far."""
        return () if self.sheet is None else self.sheet.facts


@dataclass(frozen=True)
class CodeRead:
    """The facts about what changed, what to compare with next time, and the open pull requests.

    ``pulls``: a reason code when they could not be read; ``None``: no code is connected.
    """

    changes: Changes
    pulls: OpenPulls | str | None


@dataclass(frozen=True)
class ProjectCode:
    """Reads one workspace's repository with that workspace's own GitHub key."""

    keys: GitHubKeys
    saved: Repos
    transport: httpx.AsyncBaseTransport | None = None

    async def read(  # noqa: PLR0913  # whose, how it is connected, what is known, when, what may be kept
        self,
        workspace: WorkspaceRow,
        links: Mapping[str, Link] | None,
        before: Before,
        *,
        now: datetime,
        holds_customer: Callable[[str], bool],
        wanted: Sequence[str] = (),
    ) -> CodeRead:
        """What changed in the workspace's code, and its open pull requests. Never raises."""
        since = None if before.base is None else before.base.checked_at
        found = await self._key(workspace, links)
        if isinstance(found, Changes):
            return CodeRead(found, None)
        if isinstance(found, str):
            why = STOPPED if found == SheetReason.STOPPED else ""
            facts = changes_unread(found, since, seen=before.seen, why=why)
            return CodeRead(Changes(facts, None), UNREADABLE)
        repo = found.repo or ""

        async def look(http: JsonClient) -> CodeRead:
            source = GitHubChanges(http, repo)
            pulls: OpenPulls | str
            try:
                pulls = await source.open_pulls()
            except SourceError as exc:
                pulls = exc.reason_code
            try:
                tip = await source.tip()
            except SourceError as exc:
                self._unread(workspace, exc.reason_code)
                facts = changes_unread(exc.reason_code, since, seen=before.seen)
                return CodeRead(Changes(facts, None), pulls)
            today = before.today
            if today is not None and today.repo.lower() == repo.lower() and today.commit == tip.commit:
                return CodeRead(seen_again(before.seen, today, now), pulls)
            changes = await what_changed(
                source, repo, before.base, tip, now=now, holds_customer=holds_customer, wanted=wanted
            )
            return CodeRead(changes, pulls)

        return await with_github(found.key, self.transport, look)

    async def _key(
        self, workspace: WorkspaceRow, links: Mapping[str, Link] | None
    ) -> GitHubRead | Changes | str:
        """The key and repository; or the fact that there is no code; or why that cannot be told."""
        try:
            saved = (await self.saved()).get(workspace.slug)
        except StoreError as exc:
            return exc.code.value
        read = await self.keys.for_workspace(workspace, saved, use="fact sheet")
        own = None if links is None else links.get(CONNECTOR)
        if own is not None and own.status in READABLE and (read is None or read.source != "vault"):
            self._unread(workspace, UNREADABLE)
            return UNREADABLE  # connected, but its key could not be opened: never "not connected"
        if read is not None and read.repo is not None:
            return read
        if links is None:
            return UNREADABLE
        if own is not None and own.status == "refused_now_writes":
            return SheetReason.STOPPED
        why = "no code is connected" if read is None else "no repository is chosen for this project"
        return Changes(no_code(why), None)

    @staticmethod
    def _unread(workspace: WorkspaceRow, code: str) -> None:
        say(
            get_logger("agentzaaheen.fact_sheets"),
            "fact_sheet_code_unread",
            workspace=workspace.slug,
            source="GitHub",
            code=code,
        )
