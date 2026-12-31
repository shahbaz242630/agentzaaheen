"""When an uptime change is worth a phone alert, and what it says (ADR-031).

Pure rules, no network: :class:`UptimeWatch` is fed each round of checks and
returns the alerts to send. An address must fail ``threshold`` checks in a
row before a "down" alert; one "back up" alert follows when it answers again;
nothing repeats while it stays down. Addresses already down at the first
round are reported once, so the Chairman learns of them, unless ``told``
says he was already told before a restart (9 Dec 2026: every restart of the
server used to repeat the same "down" alert). An address in ``told`` that is
up at the first round gets its one "back up" message. :attr:`UptimeWatch.told_now`
is what to keep for the next start: tokens only (:func:`alert_token`), never
an address.

Every word of an alert comes from this module's fixed template: the project's
display name, the parts' own short names (``api``, ``sign-in``: ours, from the
uptime list), counts, and our own words for each reason. Nothing a website,
log or person wrote, and never a full address (ADR-031).
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from agentzaaheen.core.sdk import UptimeReport

DEFAULT_THRESHOLD = 2
SITE = "site"
BACKEND = "backend"
# Our own words for each reason code; anything else is "not as expected".
REASON_WORDS: Mapping[str, str] = {
    "uptime.no_answer": "did not answer",
    "uptime.server_error": "server error",
    "uptime.not_found": "page not found",
    "uptime.refused": "refused the request",
    "uptime.wrong_answer": "answered as something else",
}


@dataclass(frozen=True)
class Alert:
    """One phone alert: built only from the fixed template."""

    project_id: str
    down: bool
    title: str
    message: str
    priority: str
    kind: str = SITE  # what it is about: an address (SITE) or a hosted backend (BACKEND)
    state: str = ""  # a backend's state now, one of our own codes (an address is only up or down)
    was: str | None = None  # ... and the one before (None: nothing was known)


def alert_token(project: str, url: str) -> str:
    """A short fixed code for one alerted address: safe to keep in a file (the address cannot come back)."""
    return hashlib.sha256(f"{project}\n{url}".encode()).hexdigest()[:16]


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}es"


@dataclass
class UptimeWatch:
    """Remembers each address between rounds; ``observe`` says which changes need an alert."""

    names: Mapping[str, str]
    threshold: int = DEFAULT_THRESHOLD
    told: Collection[str] = ()  # tokens of addresses alerted "down" before this start (alert_token)
    _fails: dict[tuple[str, str], int] = field(default_factory=dict)
    _alerted: set[tuple[str, str]] = field(default_factory=set)
    _rounds: int = 0

    def __post_init__(self) -> None:
        if self.threshold < 1:
            raise ValueError("the threshold must be at least one check")
        self._told_before = frozenset(self.told)

    @property
    def told_now(self) -> frozenset[str]:
        """Codes of the addresses he was told are down and not yet back up (kept for the next start)."""
        alerted = frozenset(alert_token(project, url) for project, url in self._alerted)
        if self._rounds == 0:
            return alerted | self._told_before  # nothing seen yet: keep what we were given
        return alerted

    def observe(self, reports: Mapping[str, UptimeReport]) -> list[Alert]:
        """The alerts this round of checks calls for (at most one down and one back-up per project)."""
        first = self._rounds == 0
        self._rounds += 1
        alerts: list[Alert] = []
        for project, report in sorted(reports.items()):
            newly_down: list[tuple[str | None, str]] = []
            back_up: list[str | None] = []
            for site in report.sites:
                key = (project, site.url)
                told_before = first and alert_token(project, site.url) in self._told_before
                if site.up:
                    self._fails.pop(key, None)
                    if key in self._alerted or told_before:
                        self._alerted.discard(key)
                        back_up.append(site.part)
                    continue
                self._fails[key] = self._fails.get(key, 0) + 1
                if told_before:
                    self._alerted.add(key)  # still down, and he was told before the restart: no repeat
                elif key not in self._alerted and (first or self._fails[key] >= self.threshold):
                    self._alerted.add(key)
                    newly_down.append((site.part, REASON_WORDS.get(site.reason, "not as expected")))
            if newly_down:
                alerts.append(self._down(project, report, newly_down))
            if back_up:
                alerts.append(self._up(project, report, back_up))
        return alerts

    def _name(self, project: str) -> str:
        return self.names.get(project, project)

    def _down(self, project: str, report: UptimeReport, newly: list[tuple[str | None, str]]) -> Alert:
        down = len(report.sites) - report.up
        why = ", ".join(sorted({reason for _, reason in newly}))
        counted = f"{down} of {_plural(len(report.sites), 'address')} down"
        parts = _parts([part for part, _ in newly])
        what = f"{parts} down ({why}); {counted}" if parts else f"{counted} ({why})"
        return Alert(
            project_id=project,
            down=True,
            title=f"Agent Zaaheen: {self._name(project)} is down",
            message=f"{what}. Details on the dashboard.",
            priority="high",
        )

    def _up(self, project: str, report: UptimeReport, recovered: list[str | None]) -> Alert:
        parts = _parts(recovered)
        which = parts if parts else _plural(len(recovered), "address")
        return Alert(
            project_id=project,
            down=False,
            title=f"Agent Zaaheen: {self._name(project)} is back up",
            message=f"{which} answering again; {report.up} of {len(report.sites)} up now.",
            priority="default",
        )


def _parts(parts: list[str | None]) -> str:
    """The parts' names joined, or "" when any address has no part (then counts are used instead)."""
    if not parts or any(part is None for part in parts):
        return ""
    return ", ".join(sorted({part for part in parts if part is not None}))
