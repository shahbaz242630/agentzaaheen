"""Standby start for the dashboard (ADR-047 slice 1): a copy that serves its page but reaches no one.

**How a copy knows it is in standby: a file** (``tools.standby_file``). ``--standby-file PATH``
names it; while it exists when the dashboard starts, this copy is in standby. A file
(rather than only a flag or a database row) because:

- a restore must leave the copy in standby *before* it first starts, and the
  restore step can write a file in the app data with nothing else running
  (``tools.bundle_backup put-data`` writes ``/data/standby``);
- it lives in the app data, so it is in the next backup too: a backup taken of
  a copy still in standby restores into standby again;
- the owner can see and remove it by hand if ever needed, and
  ``AGENTZAAHEEN_STANDBY=1`` (the bundle) or ``--standby`` (our server) only
  write it before the start, so there is one rule here, not three.

**What standby holds back, in one place.** The dashboard hands everything that
reaches outward or runs on a timer to :meth:`Standby.gate` as the app's start:
the mailbox reader (and its triage alerts and send checks), the connected
services' reader (it alerts the phone when a key can write), the daily summaries
and the morning briefing (ntfy and the Healthchecks ping), the Monitoring agents'
rounds, and the other timed jobs (document reads, chat clean-up, server checks,
model host tests, name list fills, re-reading). In standby that start is kept,
not run. The uptime watch still checks the sites for the page, but its phone
alerts ask :meth:`Standby.may_send` first, and approving an email reply is
refused (:class:`StandbySends`). The page and its read-only checks keep working.

**Going live** is the owner's, with their own passkey (``core.policy.standby``).
It removes the file, then starts what was kept, at once: no restart. If the file
cannot be removed, this copy is still live now, and the log says to delete it by
hand (or the next start is in standby again: the safe side).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from agentzaaheen.core.api.email_sends import EmailSendPages
from agentzaaheen.core.api.standby import StandbyStatus
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, StandbyControl, StandbyVerdict
from agentzaaheen.core.policy.email_send import SAYS, SendCode, SendOutcome, SendsPage
from agentzaaheen.core.sdk import get_logger, say
from tools import laptop_db
from tools.dashboard_switches import LaptopSwitches

Start = Callable[[], Awaitable[None]]


class Standby:
    """Whether this copy is in standby, what it keeps back while it is, and going live."""

    def __init__(self, file: Path | None) -> None:
        """In standby when ``file`` is given and exists now (read once, at start)."""
        self._file = file
        self._on = file is not None and file.exists()
        self._kept: Start | None = None
        self._lock = asyncio.Lock()
        self._log = get_logger("agentzaaheen.standby")
        if self._on:
            say(self._log, "standby_started")

    @property
    def on(self) -> bool:
        """Whether this copy is in standby now."""
        return self._on

    def may_send(self) -> bool:
        """Whether anything may be sent to anyone now (never in standby)."""
        return not self._on

    def held(self, kind: str) -> None:
        """Say that one ``kind`` of message was not sent because of standby (a fixed name of ours)."""
        say(self._log, "standby_send_held", kind=kind)

    def gate(self, start: Start | None) -> Start | None:
        """The app's start: ``start`` itself when live; in standby, kept for going live and not run."""
        if not self._on or start is None:
            return start
        self._kept = start

        async def nothing_yet() -> None:
            return None

        return nothing_yet

    async def leave(self) -> None:
        """Go live: forget the standby file, then start what was kept (once, however often it is asked)."""
        async with self._lock:
            if not self._on:
                return
            self._on = False
            if self._file is not None:
                try:
                    self._file.unlink(missing_ok=True)
                except OSError as exc:
                    say(self._log, "standby_file_not_removed", kind=type(exc).__name__)
            kept, self._kept = self._kept, None
            if kept is not None:
                await kept()
            say(self._log, "standby_left")


class LaptopStandby:
    """The standby routes' view: this copy's :class:`Standby` and the owner's passkey (with a database)."""

    def __init__(
        self, standby: Standby, switches: LaptopSwitches | None, clock: Callable[[], datetime]
    ) -> None:
        """Without ``switches`` (no database) there is no passkey here, so the page cannot go live."""
        self._standby = standby
        self._switches = switches
        self._clock = clock
        self._control: StandbyControl | None = None

    async def _made(self) -> StandbyControl:
        if self._switches is None:
            raise PasskeyError(StandbyVerdict.NOT_ALLOWED.value)
        if self._control is None:
            self._control = StandbyControl(
                await self._switches.database(),
                laptop_db.LAPTOP_TENANT,
                passkeys=await self._switches.passkey_signer(),
                clock=self._clock,
                is_on=lambda: self._standby.on,
                leave=self._standby.leave,
            )
        return self._control

    async def status(self, principal: Principal | None) -> StandbyStatus:
        """Whether this copy is in standby; whether ``principal`` may go live (unknown: asked on the try)."""
        if not self._standby.on or self._switches is None:
            return StandbyStatus(standby=self._standby.on, may_go_live=False)
        may = principal is None or (await self._made()).may_go_live(principal)
        return StandbyStatus(standby=True, may_go_live=may)

    async def options(self, *, principal: Principal) -> dict[str, Any]:
        """Options for the owner's passkey to sign going live."""
        return await (await self._made()).options(principal=principal)

    async def go_live(self, credential: dict[str, Any] | None, *, principal: Principal) -> StandbyVerdict:
        """Take this copy out of standby once the owner signed it."""
        return await (await self._made()).go_live(credential, principal=principal)


class StandbySends:
    """Approve and send, refused while this copy is in standby (nothing is signed, nothing leaves)."""

    def __init__(self, sends: EmailSendPages, standby: Standby) -> None:
        self._sends = sends
        self._standby = standby

    async def page(self, workspace_id: UUID, principal: Principal) -> SendsPage:
        """Which mailboxes can send and the newest sends (reading is never held)."""
        return await self._sends.page(workspace_id, principal)

    async def options(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> dict[str, object]:
        """Options to sign this reply; in standby the reason it cannot be sent instead."""
        if self._standby.on:
            raise PasskeyError(SendCode.STANDBY.value)
        return await self._sends.options(workspace_id, action_id, principal)

    async def send(
        self,
        workspace_id: UUID,
        action_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SendOutcome:
        """Approve and send once; in standby nothing is sent (said, and logged)."""
        if self._standby.on:
            self._standby.held("email reply")
            return SendOutcome(SendCode.STANDBY, SAYS[SendCode.STANDBY])
        return await self._sends.send(workspace_id, action_id, credential, principal=principal)
