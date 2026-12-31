"""Every project's hosted backend, watched for a change, and the one phone alert about it (30 Dec 2026).

A project's backend paused by itself, and only a card showed it: the owner heard days later. Now, once a
minute, each active project's newest backend read is compared with how it stood when he was last told
(``core.sdk.backend_watch``). A change goes to the phone once, through the uptime alerts' ntfy topic, and is
counted and kept in the timeline like a site's; the next morning briefing says it too. No agent is needed.

- **Nothing is fetched here.** The reads are those the cards show: the start's list (:class:`HeldReads`) and
  the connections of the Customize page (``LivePortfolio.held``), each read every 5 minutes.
- **Told once, across a restart too.** How each backend stood is kept in ``backend-alerted.json`` beside the
  uptime watch's file: codes and times only, a project as a short code.
- **An alert that could not be sent is tried again** at the next minute, :data:`TRIES` times in all.
- In standby this job is not started (ADR-047), and ``may_send`` is asked before anything goes out.

Another vendor plugs in as a :class:`~agentzaaheen.core.sdk.backend_watch.BackendVendor` in ``vendors``, once
its connector reads ``BackendHealth``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.net import PushClient
from agentzaaheen.core.notify import Alert, alert_token, backend_alert, backend_line, deliver
from agentzaaheen.core.sdk import BackendHealth, get_logger, say
from agentzaaheen.core.sdk.backend_watch import BackendLook, BackendVendor, Mark, advance
from agentzaaheen.plugins.connectors import supabase

VENDORS: tuple[BackendVendor, ...] = (supabase.VENDOR,)
STATE_FILE = "backend-alerted.json"
MAX_STATE_BYTES = 256 * 1024
LOOK_EVERY_S = 60.0
TRIES = 5  # to send one alert; then it is left to the dashboard, the finding and the briefing
_TOKEN = re.compile(r"[0-9a-f]{16}")

Clock = Callable[[], datetime]
HeldOf = Callable[[str, str], HeldRead | None]


class HeldReads:
    """The newest backend read of each project on a start's list, by (project, vendor); swapped whole."""

    def __init__(self, vendor: str, every: timedelta) -> None:
        self._vendor = vendor
        self._every = every
        self._held: dict[str, HeldRead] = {}

    def add(self, reads: Mapping[str, BackendHealth | str], at: datetime) -> None:
        """One round of reads: each project's health, or the reason code of its failure."""
        now: dict[str, HeldRead] = {}
        for project, read in reads.items():
            before = self._held.get(project, HeldRead(self._every))
            now[project] = before.failed(read, at) if isinstance(read, str) else before.good(read)
        self._held = now

    def of(self, project: str, vendor: str) -> HeldRead | None:
        """``project``'s newest read from ``vendor`` (``None``: it is not on this list)."""
        return self._held.get(project) if vendor == self._vendor else None


@dataclass(frozen=True)
class Told:
    """How one backend stood at the last look, and when a change of it was last told (``None``: never)."""

    mark: Mark
    told_at: datetime | None = None


class LaptopBackends:
    """Looks at every project's backend once a minute and tells the owner's phone about a change, once."""

    def __init__(  # noqa: PLR0913  # the vendors, the reads, the projects, the clock, and how it is told
        self,
        *,
        held: Sequence[HeldOf],
        directory: WorkspaceDirectory,
        clock: Clock,
        vendors: Sequence[BackendVendor] = VENDORS,
        topic: SecretStr | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        may_send: Callable[[], bool] | None = None,
        on_alerts: Callable[[Sequence[Alert]], None] | None = None,
        state: Path | None = None,
        every_s: float = LOOK_EVERY_S,
    ) -> None:
        """``held``: where reads are kept, the first that knows a project wins (the page before the lists)."""
        self._held = tuple(held)
        self._directory = directory
        self._clock = clock
        self._vendors = tuple(vendors)
        self._topic = topic
        self._transport = transport
        self._may_send = may_send
        self._on_alerts = on_alerts
        self._state = state
        self._every_s = every_s
        self._log = get_logger("agentzaaheen.backends")
        self._told = self._read_state()
        self._tries: dict[str, int] = {}
        self._task: asyncio.Task[None] | None = None

    def looks(self, project: str) -> tuple[tuple[BackendVendor, BackendLook], ...]:
        """``project``'s own backends and the newest read of each (none: it has no backend connected)."""
        found = []
        for vendor in self._vendors:
            held = next((h for of in self._held if (h := of(project, vendor.id)) is not None), None)
            if held is not None:
                health = held.read if isinstance(held.read, BackendHealth) else None
                look = BackendLook(held.schedule, health, held.failures, held.failing_since, held.code)
                found.append((vendor, look))
        return tuple(found)

    async def round(self) -> int:
        """Look once at every active project's backends; how many changes were told."""
        now = self._clock()
        kept, told = dict(self._told), 0
        for workspace in self._directory.all():
            for vendor, look in self.looks(workspace.slug):
                token = alert_token(workspace.slug, vendor.id)
                before = kept.get(token, Told(Mark()))
                mark, change = advance(look, before.mark, now)
                if change is None:
                    kept[token] = Told(mark, before.told_at)
                    continue
                if not await self._tell(token, backend_alert(workspace.slug, workspace.name, vendor, change)):
                    continue  # not sent: the mark stays, so the next look finds the same change
                kept[token] = Told(mark, now)
                told += 1
                say(self._log, "backend_changed", project=workspace.slug, source=vendor.id,
                    status=change.stand.value)  # fmt: skip
        self._keep(kept)
        return told

    def lines(self, since: datetime) -> tuple[str, ...]:
        """The briefing's lines: each active project's backend whose change was told since ``since``."""
        out = []
        for workspace in self._directory.all():
            for vendor in self._vendors:
                told = self._told.get(alert_token(workspace.slug, vendor.id))
                if told is not None and told.told_at is not None and told.told_at >= since:
                    out.append(backend_line(workspace.name, vendor, told.mark))
        return tuple(out)

    async def start(self) -> None:
        """Start looking (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop looking."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        while True:
            try:
                await self.round()
            except Exception as exc:  # noqa: BLE001  # a failed look must never end the looks
                say(self._log, "backend_look_failed", kind=type(exc).__name__)
            await asyncio.sleep(self._every_s)

    async def _tell(self, token: str, alert: Alert) -> bool:
        """Send ``alert`` and count it; ``False``: it did not go out and is worth another try."""
        if self._topic is not None:
            if self._may_send is not None and not self._may_send():
                say(self._log, "standby_send_held", kind="phone alert")
            else:
                async with PushClient(self._topic, transport=self._transport) as pusher:
                    sent = await deliver([alert], pusher)
                self._tries[token] = self._tries.get(token, 0) + 1
                if not sent and self._tries[token] < TRIES:
                    return False
        self._tries.pop(token, None)
        if self._on_alerts is not None:
            self._on_alerts([alert])
        return True

    def _read_state(self) -> dict[str, Told]:
        """How each backend stood at the last run, or nothing (then a trouble may be told once more)."""
        if self._state is None or not self._state.exists():
            return {}
        try:
            raw = self._state.read_bytes()
            data = json.loads(raw) if len(raw) <= MAX_STATE_BYTES else None
            found = data.get("backends") if isinstance(data, dict) else None
            if not isinstance(found, dict):
                raise ValueError("not a list of backends")  # one place says why
            return {token: _told(kept) for token, kept in found.items() if _TOKEN.fullmatch(token)}
        except (OSError, ValueError) as exc:
            say(self._log, "backend_state_unreadable", kind=type(exc).__name__)
            return {}

    def _keep(self, told: dict[str, Told]) -> None:
        """Keep how each backend stands now (a new file swapped in, so a crash never leaves half a file)."""
        if told == self._told:
            return
        self._told = told
        if self._state is None:
            return
        out = {
            token: {"mark": t.mark.text(), "told_at": None if t.told_at is None else t.told_at.isoformat()}
            for token, t in sorted(told.items())
        }
        part = self._state.with_name(self._state.name + ".part")
        try:
            part.write_text(json.dumps({"backends": out}), encoding="utf-8")
            os.replace(part, self._state)
        except OSError as exc:
            say(self._log, "backend_state_not_saved", kind=type(exc).__name__)


def _told(kept: object) -> Told:
    if not isinstance(kept, dict) or not isinstance(kept.get("mark"), str):
        raise ValueError("not a backend's state")
    at = kept.get("told_at")
    told_at = datetime.fromisoformat(at) if isinstance(at, str) else None
    if told_at is not None and told_at.tzinfo is None:
        raise ValueError("a kept time names its zone")
    return Told(Mark.read(kept["mark"]), told_at)
