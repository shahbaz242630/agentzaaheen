"""What a project's fact sheet says about its code, read with the project's own GitHub key (31 Dec 2026).

The key and repository come from the one GitHub rule (``GitHubKeys``, G25), looked up at each read and
never kept. That rule answers "nothing to read with" both when GitHub is not connected and when the
vault could not be opened just then. A sheet must not mix those up, so the project's own connection is
asked too: only a project with no GitHub connection is told that no code is connected.

A look costs three small calls while nothing was pushed. Everything else is read only when the main
branch moved since the last look. The look and each part have a time limit of their own, so a slow part
neither loses nor holds back the others.

**A read that only knows less** than one of the last :data:`GOOD_FOR` does not replace it: the facts about
the code stay as they were read, with a note that says so and why. That holds for this part of the sheet
alone; everything else on it is always as it is now.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

import httpx

from agentzaaheen.core.api.fact_changes import (
    KEPT,
    Changes,
    Checkpoint,
    changes_unread,
    kept_from,
    knows_less,
    no_code,
    seen_again,
    what_changed,
)
from agentzaaheen.core.api.fact_standing import Link
from agentzaaheen.core.net import JsonClient
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.sdk.code_review import OpenPulls
from agentzaaheen.core.sdk.fact_sheet import Fact, FactSheet, FactState, Section, SheetReason, quote_of
from agentzaaheen.core.store import StoreError, WorkspaceRow
from agentzaaheen.plugins.connectors.github import GitHubChanges
from tools.dashboard_adding import with_github
from tools.dashboard_github_keys import CONNECTOR, READABLE, GitHubKeys, GitHubRead
from tools.dashboard_profile import Repos

UNREADABLE = "source.unavailable"
TOO_SLOW = "net.timeout"
READ_WITHIN_S = 45.0  # for each of the five steps of one project: slow answers must end some time
GOOD_FOR = timedelta(hours=2)  # how long what was read of the code is kept when less can be read now
STOPPED = "Reading was stopped: the key can now change things, so the owner must give a new read-only one."


@dataclass(frozen=True)
class Before:
    """What is known from the sheets made before.

    ``starts``: where the changes may count from, the best first (the job chooses: ``_before``). ``lost``:
    something was kept that no longer reads. ``sheet``, ``base`` and ``reached``: the newest sheet, what it
    counted from and how far it went.
    """

    starts: tuple[Checkpoint, ...] = ()
    lost: bool = False
    sheet: FactSheet | None = None
    base: Checkpoint | None = None
    reached: Checkpoint | None = None

    @property
    def carried(self) -> Checkpoint | None:
        """What the next sheet keeps counting from when nothing better is known."""
        return self.base or self.reached

    def start_in(self, repo: str) -> Checkpoint | None:
        """Where the changes of ``repo`` count from."""
        return next((one for one in self.starts if one.repo.lower() == repo.lower()), None)

    def seen_in(self, repo: str) -> tuple[Fact, ...]:
        """The newest sheet's facts, if they are about ``repo``: another repository's are no news here."""
        about = self.reached or self.base
        same = about is not None and about.repo.lower() == repo.lower()
        return self.sheet.facts if self.sheet is not None and same else ()


@dataclass(frozen=True)
class CodeRead:
    """The facts about what changed, what they count from, and the open pull requests.

    ``pulls``: a reason code when they could not be read; ``None``: no code is connected.
    """

    changes: Changes
    pulls: OpenPulls | str | None
    base: Checkpoint | None = None


@dataclass(frozen=True)
class ProjectCode:
    """Reads one workspace's repository with that workspace's own GitHub key."""

    keys: GitHubKeys
    saved: Repos
    transport: httpx.AsyncBaseTransport | None = None
    within_s: float = READ_WITHIN_S

    async def read(  # noqa: PLR0913  # whose, how it is connected, what is known, when, what may be kept
        self,
        workspace: WorkspaceRow,
        links: Mapping[str, Link] | None,
        before: Before,
        *,
        now: datetime,
        holds_customer: Callable[[str], bool],
        wanted: Sequence[str] | None = (),
    ) -> CodeRead:
        """What changed in the workspace's code, and its open pull requests. Never raises.

        ``wanted``: the documents a person approved; ``None``: they could not be read.
        """
        found = await self._key(workspace, links)
        if isinstance(found, Changes):
            return CodeRead(found, None, before.carried)
        if isinstance(found, str):  # which repository it would be is not known either: no older facts
            why = STOPPED if found == SheetReason.STOPPED else ""
            since = None if before.carried is None else before.carried.commits.checked_at
            return CodeRead(Changes(changes_unread(found, since, why=why), None), UNREADABLE, before.carried)
        look = _Look(found.repo or "", before, now, holds_customer, wanted, self.within_s)
        try:
            return await with_github(found.key, self.transport, look.look)
        except SourceError as exc:
            self._unread(workspace, exc.reason_code)
            return look.unread(exc.reason_code)
        except TimeoutError:
            self._unread(workspace, TOO_SLOW)
            return look.unread(TOO_SLOW)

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


class _Look:
    """One look at one repository. What it learnt before a failure still counts."""

    def __init__(  # noqa: PLR0913, PLR0917  # as ProjectCode.read
        self,
        repo: str,
        before: Before,
        now: datetime,
        holds_customer: Callable[[str], bool],
        wanted: Sequence[str] | None,
        within_s: float,
    ) -> None:
        self._repo = repo
        self._before = before
        self._now = now
        self._holds_customer = holds_customer
        self._wanted = wanted
        self._within_s = within_s
        self._base = before.start_in(repo)
        self._pulls: OpenPulls | str = UNREADABLE

    async def look(self, http: JsonClient) -> CodeRead:
        """The open pull requests, then what changed. Raises ``SourceError`` if the tip cannot be read."""
        source, before, base = GitHubChanges(http, self._repo), self._before, self._base
        async with asyncio.timeout(self._within_s):
            try:
                self._pulls = await source.open_pulls()
            except SourceError as exc:
                self._pulls = exc.reason_code
            tip = await source.tip()
        reached = before.reached
        same = reached is not None and base is not None and base == before.base
        if reached is not None and same and reached.is_at(tip.commit) and self._same_documents(reached):
            return CodeRead(seen_again(self._seen(), reached, self._now), self._pulls, base)
        first = SheetReason.FIRST_CHECK
        if before.starts:
            first = SheetReason.OTHER_REPO
        elif before.lost:
            first = SheetReason.KEPT_UNREADABLE
        changes = await what_changed(
            source, self._repo, base, tip, now=self._now, holds_customer=self._holds_customer,
            wanted=self._wanted, first=first, within_s=self._within_s,
        )  # fmt: skip
        return self._better(changes)

    def _better(self, changes: Changes) -> CodeRead:
        """``changes``, or what an earlier look read of the same code, while that says more and is recent."""
        before = self._before
        held = [fact for fact in self._seen() if fact.section is Section.CHANGES and fact.id != KEPT]
        main = next((fact for fact in held if fact.id == "changes.main"), None)
        why = next((f.reason for f in changes.facts if f.state is FactState.UNKNOWN), None)
        if (
            main is not None
            and main.read_at is not None
            and self._now - main.read_at < GOOD_FOR
            and before.reached is not None
            and why is not None
            and knows_less(changes.facts, held)
        ):
            return CodeRead(
                Changes(kept_from(held, why, main.read_at), before.reached), self._pulls, before.base
            )
        return CodeRead(changes, self._pulls, self._base)

    def _seen(self) -> list[Fact]:
        """The newest sheet's facts about this repository, their quotes checked again: names are added."""
        facts = []
        for fact in self._before.seen_in(self._repo):
            quotes = tuple(quote_of(q.kind, q.text, self._holds_customer) for q in fact.quotes)
            facts.append(fact.model_copy(update={"quotes": quotes}))
        return facts

    def _same_documents(self, reached: Checkpoint) -> bool:
        return self._wanted is not None and reached.wanted == tuple(self._wanted)

    def unread(self, code: str) -> CodeRead:
        """The newest commit could not be read, or not in time."""
        since = None if self._base is None else self._base.commits.checked_at
        facts = changes_unread(code, since, seen=self._seen())
        read = self._better(Changes(facts, None))
        return replace(read, base=read.base or self._before.carried)
