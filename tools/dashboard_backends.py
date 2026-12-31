"""Every project's hosted backend, watched for a change, and the owner's phone told of it (30 Dec 2026).

A project's backend paused by itself, and only a card showed it: the owner heard days later. Now each active
project's newest backend read is compared, every few seconds, with how it last stood
(``core.sdk.backend_watch``). A change goes to the phone through the uptime alerts' ntfy topic, to the
timeline, and into the next morning briefing. No agent is needed.

What the reads say and what the phone was told are kept apart (:class:`Kept`), so:

- **Told means sent.** An alert that did not go out is tried again, a little later each time
  (:data:`GAPS`), for as long as it is news. A trouble that ended before it could be told is told together
  with its end, never as an end alone.
- **A trouble that lasts always reaches the phone, whatever came before**, within the longer of
  :data:`QUIET` and the last of :data:`GAPS`, and the last message sent matches how the backend stands
  (``tests/unit/test_backend_alert_rule.py`` tries this on any order of events). So a trouble is told again
  when the backend was fine in between, also if "healthy again" was never sent.
- **Not repeated by a restart.** What was told is kept in ``backend-alerted.json`` beside the uptime watch's
  file, straight after each send: codes and times only, a project as a short code. A stop in the moment
  between the send and the save can repeat that one message; losing it would be worse.
- **One that comes and goes is not told each time.** After two messages in a day about a backend, the next
  waits :data:`QUIET` from the last; "healthy again", and the same trouble again, are told only once they
  have held that long. What is then sent is how it stands at that moment.
- **Projects that change together share one message** that names each of them.
- **One project never stops another:** each is judged on its own, and a message that is refused for one
  project's sake is sent again project by project.

Nothing is fetched here: the reads are those the cards show, the start's list (:class:`HeldReads`) and the
connections of the Customize page (``LivePortfolio.held``). In standby this job is not started (ADR-047), and
``may_send`` is asked before anything goes out: what is held stays not told.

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
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.net import NetError, NetErrorCode, PushClient
from agentzaaheen.core.notify import (
    Alert,
    BackendNews,
    alert_token,
    backend_alert,
    backend_line,
    backends_message,
)
from agentzaaheen.core.sdk import BackendHealth, BackendState, get_logger, say
from agentzaaheen.core.sdk.backend_watch import (
    BackendChange,
    BackendLook,
    BackendVendor,
    Mark,
    Stand,
    advance,
)
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.plugins.connectors import supabase

VENDORS: tuple[BackendVendor, ...] = (supabase.VENDOR,)
STATE_FILE = "backend-alerted.json"
MAX_STATE_BYTES = 256 * 1024
LOOK_EVERY_S = 10.0  # it only compares what is held already, so it costs nothing to look often
# How long after each failed send the next try is; the last one repeats for as long as it is news.
GAPS = tuple(timedelta(minutes=m) for m in (1, 2, 4, 8, 15, 30, 60))
QUIET = timedelta(hours=1)
DAY = timedelta(days=1)
MESSAGE_BYTES = 3_000  # of one message for several projects (the push client's own limit is a little higher)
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
        now = dict(self._held)
        for project, read in reads.items():
            before = now.get(project, HeldRead(self._every))
            now[project] = before.failed(read, at) if isinstance(read, str) else before.good(read)
        self._held = now

    def saw(self, project: str, state: BackendState) -> None:
        """``project``'s state, read alone between two full reads."""
        before = self._held.get(project)
        if before is not None:
            self._held = {**self._held, project: before.saw(state)}

    def of(self, project: str, vendor: str) -> HeldRead | None:
        """``project``'s newest read from ``vendor`` (``None``: it is not on this list)."""
        return self._held.get(project) if vendor == self._vendor else None


@dataclass(frozen=True)
class Missed:
    """A trouble the phone has not been told of: which, and when it was first seen."""

    stand: Stand
    bad_at: datetime | None


@dataclass(frozen=True)
class Kept:
    """One backend between looks: how its reads say it stands, and what the owner's phone was told."""

    mark: Mark = field(default_factory=Mark)
    changed_at: datetime | None = None  # when it last changed (None: never, since it was first seen)
    told: Stand = Stand.FINE  # what the phone was last told; nothing told yet is "fine"
    fine_since: bool = False  # it was fine again after that, and the phone was not told
    missed: Missed | None = None  # a trouble since then that it was not told of
    sent: tuple[datetime, ...] = ()  # when the last two messages about it went out

    def changed(self, mark: Mark, change: BackendChange, now: datetime) -> Kept:
        """After a change its reads settled."""
        if change.stand is Stand.FINE:
            return replace(self, mark=mark, changed_at=now, fine_since=self.told is not Stand.FINE)
        missed = Missed(change.stand, change.bad_at) if self.told is Stand.FINE else self.missed
        return replace(self, mark=mark, changed_at=now, missed=missed)

    def was_told(self, now: datetime) -> Kept:
        """After a message with how it stands now went out."""
        stand = self.mark.stand or Stand.FINE
        return replace(self, told=stand, fine_since=False, missed=None, sent=(*self.sent, now)[-2:])

    def news(self, now: datetime) -> tuple[BackendChange, bool] | None:
        """What the phone does not know yet, and whether it is a trouble that came and went untold."""
        stand, mark = self.mark.stand, self.mark
        if stand is None or (stand is self.told and not self.again):
            gone = self.missed if stand is Stand.FINE else None
            if gone is None or self.changed_at is None or now - self.changed_at > DAY:
                return None  # nothing new, or it was over so long ago that it is no news
            return BackendChange(Stand.FINE, gone.stand, None, gone.bad_at, self.changed_at), True
        at = self.changed_at or now
        return BackendChange(stand, self.told, mark.fine_at, mark.bad_at, at), False

    @property
    def again(self) -> bool:
        """Whether it is in the very trouble the phone was told of, but was fine in between."""
        return self.fine_since and self.mark.stand is self.told

    def due(self, now: datetime) -> bool:
        """Whether its news may go out now, or waits because this backend comes and goes."""
        recent = [at for at in self.sent if timedelta(0) <= now - at < DAY]  # a time ahead: the clock moved
        if len(recent) < 2:
            return True
        lasting = self.mark.stand is Stand.FINE or self.again
        since = self.changed_at if lasting else recent[-1]
        return since is None or not timedelta(0) <= now - since < QUIET


@dataclass(frozen=True)
class _Due:
    token: str
    news: BackendNews


class LaptopBackends:
    """Looks at every project's backend and tells the owner's phone about a change, once."""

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
        """``held``: where reads are kept, the first that knows a project wins (the page before the lists).

        ``on_alerts`` is given each change as it is seen (the timeline), whether or not the phone was told.
        """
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
        self._kept = self._read_state()
        self._saved = dict(self._kept)
        self._tries: dict[str, tuple[int, datetime]] = {}  # failed sends in a row, and when to try next
        self._task: asyncio.Task[None] | None = None

    def looks(self, project: str) -> tuple[tuple[BackendVendor, BackendLook], ...]:
        """``project``'s own backends and the newest read of each (none: it has no backend connected)."""
        found = []
        for vendor in self._vendors:
            held = next((h for of in self._held if (h := of(project, vendor.id)) is not None), None)
            if held is not None:
                health = held.read if isinstance(held.read, BackendHealth) else None
                look = BackendLook(
                    every=held.schedule,
                    health=health,
                    state=held.state,
                    state_newest=held.state_newest,
                    failures=held.failures,
                    failing_since=held.failing_since,
                    code=held.code,
                )
                found.append((vendor, look))
        return tuple(found)

    async def round(self) -> int:
        """Look once at every active project's backends; how many of them the phone was told about."""
        now = self._clock()
        due: list[_Due] = []
        self._forget_removed()
        for workspace in self._directory.all():
            for vendor in self._vendors:
                try:
                    found = self._judge(workspace, vendor, now)
                except Exception as exc:  # noqa: BLE001  # one project's trouble must never hide another's
                    say(self._log, "backend_unjudged", project=workspace.slug, source=vendor.id,
                        kind=type(exc).__name__)  # fmt: skip
                    continue
                if found is not None:
                    due.append(found)
        self._keep()
        if not due or self._topic is None or (self._may_send is not None and not self._may_send()):
            return 0
        return await self._tell(due, now)

    def _forget_removed(self) -> None:
        """Drop what is kept of projects that are no longer here (one brought back starts afresh)."""
        here = {alert_token(w.slug, v.id) for w in self._directory.all() for v in self._vendors}
        self._kept = {token: kept for token, kept in self._kept.items() if token in here}

    def _judge(self, workspace: WorkspaceRow, vendor: BackendVendor, now: datetime) -> _Due | None:
        """Take in one backend's newest read; what to tell about it now, if anything."""
        look = next((look for found, look in self.looks(workspace.slug) if found.id == vendor.id), None)
        if look is None:
            return None
        token = alert_token(workspace.slug, vendor.id)
        before = self._kept.get(token, Kept())
        mark, change = advance(look, before.mark, now)
        kept = replace(before, mark=mark) if change is None else before.changed(mark, change, now)
        self._kept[token] = kept
        if change is not None:
            self._tries.pop(token, None)  # other news than what failed to go out: tried at once
            say(self._log, "backend_changed", project=workspace.slug, source=vendor.id,
                status=change.stand.value)  # fmt: skip
            if self._on_alerts is not None:
                self._on_alerts([backend_alert(BackendNews(workspace.slug, workspace.name, vendor, change))])
        news = kept.news(now)
        if news is None:
            self._tries.pop(token, None)
            return None
        _, again = self._tries.get(token, (0, now))
        waiting = now < again <= now + GAPS[-1]  # further ahead than any gap: the clock was set back
        if waiting or not kept.due(now):
            return None
        return _Due(token, BackendNews(workspace.slug, workspace.name, vendor, *news))

    async def _tell(self, due: Sequence[_Due], now: datetime) -> int:
        """Send what is due, projects that changed together in one message; how many were told."""
        told = 0
        for group in _groups(due):
            code = await self._send([one.news for one in group])
            if code == NetErrorCode.BLOCKED.value and len(group) > 1:
                # Refused before it left, for what one of them holds: the others are told on their own.
                for one in group:
                    told += self._sent([one], await self._send([one.news]), now)
                continue
            told += self._sent(group, code, now)
        return told

    async def _send(self, news: Sequence[BackendNews]) -> str | None:
        """One message; ``None`` when the push service took it, else why not (never raised)."""
        if self._topic is None:  # pragma: no cover  # round() asked already
            return NetErrorCode.BLOCKED.value
        try:
            async with PushClient(self._topic, transport=self._transport) as pusher:
                if len(news) == 1:
                    alert = backend_alert(news[0])
                    await pusher.send(alert.title, alert.message, priority=alert.priority)
                else:
                    title, lines, priority = backends_message(news)
                    await pusher.send_lines(title, lines, priority=priority)
        except NetError as exc:
            return exc.reason_code
        except Exception:  # noqa: BLE001  # whatever it was, it is not told, and it must not end the looks
            return NetErrorCode.CLIENT_ERROR.value
        return None

    def _sent(self, group: Sequence[_Due], code: str | None, now: datetime) -> int:
        """Keep, at once, how a send went for each backend in it; how many were told."""
        if code is None:
            for one in group:
                self._tries.pop(one.token, None)
                self._kept[one.token] = self._kept[one.token].was_told(now)
                say(self._log, "backend_told", project=one.news.project, source=one.news.vendor.id,
                    status=one.news.change.stand.value)  # fmt: skip
            self._keep()
            return len(group)
        gap = GAPS[0]
        for one in group:
            tries, _ = self._tries.get(one.token, (0, now))
            gap = GAPS[min(tries, len(GAPS) - 1)]
            self._tries[one.token] = (tries + 1, now + gap)
        say(self._log, "backend_not_told", count=len(group), code=code, delay_s=int(gap.total_seconds()))
        return 0

    def lines(self, since: datetime) -> tuple[str, ...]:
        """The briefing's lines: each project's backend that changed since ``since``, troubles first."""
        out: list[tuple[bool, str]] = []
        for workspace in self._directory.all():
            for vendor in self._vendors:
                token = alert_token(workspace.slug, vendor.id)
                kept = self._kept.get(token)
                if kept is not None and kept.changed_at is not None and kept.changed_at >= since:
                    line = backend_line(workspace.name, vendor, kept.mark, untold=token in self._tries)
                    out.append((kept.mark.stand is Stand.FINE, line))
        return tuple(line for _, line in sorted(out, key=lambda found: found[0]))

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

    def _read_state(self) -> dict[str, Kept]:
        """How each backend stood at the last run, or nothing (then a trouble may be told once more)."""
        if self._state is None or not self._state.exists():
            return {}
        try:
            raw = self._state.read_bytes()
            data = json.loads(raw) if len(raw) <= MAX_STATE_BYTES else None
            found = data.get("backends") if isinstance(data, dict) else None
            if not isinstance(found, dict):
                raise ValueError("not a list of backends")  # one place says why
            return {token: _read_kept(kept) for token, kept in found.items() if _TOKEN.fullmatch(token)}
        except (OSError, ValueError) as exc:
            say(self._log, "backend_state_unreadable", kind=type(exc).__name__)
            return {}

    def _keep(self) -> None:
        """Keep how each backend stands now (a new file swapped in, so a crash never leaves half a file)."""
        if self._state is None or self._kept == self._saved:
            return
        out = {token: _write_kept(kept) for token, kept in sorted(self._kept.items())}
        part = self._state.with_name(self._state.name + ".part")
        try:
            part.write_text(json.dumps({"backends": out}), encoding="utf-8")
            os.replace(part, self._state)
        except OSError as exc:
            say(self._log, "backend_state_not_saved", kind=type(exc).__name__)
            return
        self._saved = dict(self._kept)


def _groups(due: Sequence[_Due]) -> list[list[_Due]]:
    """``due`` in as few messages as hold every project's name."""
    groups: list[list[_Due]] = []
    for one in due:
        if groups:
            _, lines, _ = backends_message([d.news for d in (*groups[-1], one)])
            if len("\n".join(lines).encode()) <= MESSAGE_BYTES:
                groups[-1].append(one)
                continue
        groups.append([one])
    return groups


def _write_kept(kept: Kept) -> dict[str, object]:
    missed = kept.missed
    return {
        "mark": kept.mark.text(),
        "changed_at": _iso(kept.changed_at),
        "told": kept.told.value,
        "fine_since": kept.fine_since,
        "missed": None if missed is None else [missed.stand.value, _iso(missed.bad_at)],
        "sent": [_iso(at) for at in kept.sent],
    }


def _read_kept(data: object) -> Kept:
    if not isinstance(data, dict) or not isinstance(data.get("mark"), str):
        raise ValueError("not a backend's state")
    missed, sent = data.get("missed"), data.get("sent", [])
    if not isinstance(sent, list) or not (missed is None or (isinstance(missed, list) and len(missed) == 2)):
        raise ValueError("not a backend's state")
    times = [_time(at) for at in sent[-2:]]
    return Kept(
        mark=Mark.read(data["mark"]),
        changed_at=_time(data.get("changed_at")),
        told=Stand(data.get("told", Stand.FINE.value)),
        fine_since=data.get("fine_since") is True,
        missed=None if missed is None else Missed(Stand(missed[0]), _time(missed[1])),
        sent=tuple(at for at in times if at is not None),
    )


def _iso(at: datetime | None) -> str | None:
    return None if at is None else at.isoformat()


def _time(text: object) -> datetime | None:
    if text is None:
        return None
    at = datetime.fromisoformat(text) if isinstance(text, str) else None
    if at is None or at.tzinfo is None:
        raise ValueError("a kept time names its zone")
    return at
