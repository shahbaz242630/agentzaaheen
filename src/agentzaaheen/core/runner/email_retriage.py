"""Re-triage: another look by the private model at emails it never classified (ADR-045 E3, migration 0056).

Two kinds of email never got the model's look: those it failed on after its last try
(``triage.model_failed``) and those sorted while no private model could read customer data
(``triage.rules_only``). An owner or admin may ask for another look (``core.policy.email_retriage``,
or ``python -m tools.email_retriage`` on the server); that only marks the emails. This job takes
the look, inside the mailbox reader's own round (:class:`~agentzaaheen.core.runner.email_triage.TriageJob`
hands it the time new mail did not need), so:

- **Bounded, never in the way of new mail.** At most :data:`PER_ROUND` marked emails per mailbox per
  poll, newest first, only when no new email is waiting, and only within the round's spare time;
  each call to the model has the same timeout as live triage (the same classifier).
- **The same private model, never a cloud model.** It is the classifier live triage uses (asked only
  while ``data_allowed`` says it may have customer data, ADR-023/026). With no private model nothing is
  asked and the marks wait. When the model may not read customer data right now (``closed``), the marks
  wait for a later round.
- **Only up.** The code rules run again with the workspace's lists of today, the model's answer is
  checked as in live triage (low confidence: at least L3), and then the class is the higher of that
  and the class the email had (:func:`~agentzaaheen.core.sdk.email_triage.never_lower`); the database
  refuses anything lower too. A model failure changes nothing (the email keeps its class, already
  fail-closed) and takes the mark off, so a person can ask again later.
- **Severe.** An email that becomes L4 now is told to the owner's phone exactly like a new severe
  email, but only if it **arrived within the last 24 hours** (:data:`ALERT_WITHIN`). An older one is
  not alerted: a phone alert says "act now", and an email that is days old is shown, not shouted
  about (the drafts page shows its class, and the log line says why there was no alert). This job runs
  only inside the mailbox reader, which never runs while the copy is in standby (ADR-047), so nothing
  is ever sent from a copy in standby.
- **Audited.** Each look writes ``email.retriaged`` (the class before and after, the rules, the model,
  its confidence; never the email's words) and, when it raised the class to L3 or L4,
  ``email.escalated``, in the same transaction as the change.

This job never drafts and never sends an email.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Protocol
from uuid import uuid4

from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.runner.email_triage import (
    TRIAGE_ACTOR,
    Alert,
    Classifier,
    ModelFailure,
    StoreTriage,
    facts_of,
    tell_owner,
)
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.email_triage import (
    MailClass,
    ModelOutcome,
    ModelVerdict,
    Triage,
    TriageSettings,
    final_class,
    never_lower,
    rule_verdict,
)
from agentzaaheen.core.store import ConnectionRow, Scoped
from agentzaaheen.core.store.email_triage import AskedEmail, Classification, EmailTriageRows

PER_ROUND = 5  # marked emails looked at per mailbox per poll (a CPU model reads one in about 36 s)
ALERT_WITHIN = timedelta(hours=24)  # an email newly found severe is told to the phone only this fresh
MAX_RULES_DETAIL = 200  # characters of rule ids in one audit detail (all of them are in the class row)


class RetriageStore(Protocol):
    """What re-triage reads and keeps (:class:`StoreRetriage` in real use)."""

    async def asked(self, row: ConnectionRow, limit: int) -> Sequence[AskedEmail]:
        """This mailbox's emails waiting for another look, newest first."""
        ...

    async def own_addresses(self, row: ConnectionRow) -> frozenset[str]:
        """The connection's own addresses: its mailbox's and its shared ones' (their own sends are L0)."""
        ...

    async def settings(self, row: ConnectionRow) -> TriageSettings:
        """The workspace's lists as they are now."""
        ...

    async def workspace_name(self, row: ConnectionRow) -> str:
        """The workspace's name, for the owner's alert."""
        ...

    async def save_retriage(
        self, row: ConnectionRow, item: AskedEmail, triage: Triage | None, at: datetime
    ) -> bool:
        """Keep what the look found (``None``: nothing changes but the mark), audited; False if not asked."""
        ...


class _Look(Enum):
    """How one look ended."""

    KEPT = "kept"  # the class stayed (the model's outcome is kept with it)
    RAISED = "raised"
    FAILED = "failed"  # the model failed: nothing changed but the mark
    GONE = "gone"  # looked at meanwhile, or the mark was taken off


@dataclass(frozen=True)
class _Where:
    """One mailbox's round: where it is, the lists of today, the model's label."""

    row: ConnectionRow
    project: str
    settings: TriageSettings
    label: str


class RetriageJob:
    """Takes another look at a mailbox's marked emails with the round's spare time; alerts a fresh L4."""

    def __init__(  # noqa: PLR0913  # the store, the model (or none), the phone (or none), then the timing
        self,
        store: RetriageStore,
        classifier: Classifier | None,
        alert: Alert | None,
        *,
        clock: Callable[[], datetime],
        per_round: int = PER_ROUND,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._classifier = classifier
        self._alert = alert
        self._clock = clock
        self._per_round = per_round
        self._monotonic = monotonic
        self._log = get_logger("agentzaaheen.email")

    async def round(self, row: ConnectionRow, project: str, *, budget_s: float) -> int:
        """Look again at up to :data:`PER_ROUND` marked emails within ``budget_s``; how many were seen."""
        classifier = self._classifier
        if classifier is None:
            return 0  # no private model may read email now: the marks wait
        items = await self._store.asked(row, self._per_round)
        if not items:
            return 0
        own = await self._store.own_addresses(row)
        lists = await self._store.settings(row)
        settings = replace(lists, own_addresses=own)
        where = _Where(row, project, settings, classifier.label)
        started = self._monotonic()
        ends: list[_Look] = []
        for item in items:
            if self._monotonic() - started >= budget_s:
                break
            answer = await classifier.classify(item.email.id, item.email.subject, item.email.body)
            if isinstance(answer, ModelFailure) and answer.kind == "closed":
                say(self._log, "email_retriage_closed", source=row.connector, project=project,
                    model=where.label, count=len(items) - len(ends))  # fmt: skip
                break
            ends.append(await self._one(where, item, answer))
        looked = sum(end is not _Look.GONE for end in ends)
        say(self._log, "email_retriaged", source=row.connector, project=project, model=where.label,
            count=looked, entries=ends.count(_Look.RAISED), failing=ends.count(_Look.FAILED),
            skipped=len(items) - len(ends))  # fmt: skip
        return looked

    async def _one(self, where: _Where, item: AskedEmail, answer: ModelVerdict | ModelFailure) -> _Look:
        """Keep one look's result (or that it failed); alert when it newly made a fresh email severe."""
        row, project = where.row, where.project
        if isinstance(answer, ModelFailure):
            say(self._log, "email_retriage_failed", source=row.connector, project=project, model=where.label,
                kind=answer.kind, code=answer.code, chars=answer.chars)  # fmt: skip
            done = await self._store.save_retriage(row, item, None, self._clock())
            return _Look.FAILED if done else _Look.GONE
        before = MailClass(item.mail_class)
        rules = rule_verdict(facts_of(item.email), where.settings)
        fresh = final_class(
            rules, answer, outcome=ModelOutcome.ANSWERED, label=where.label, settings=where.settings
        )
        triage = never_lower(before, item.category, item.rule_ids, fresh)
        now = self._clock()
        if not await self._store.save_retriage(row, item, triage, now):
            return _Look.GONE  # looked at meanwhile, or the mark was taken off
        if triage.mail_class.rank <= before.rank:
            return _Look.KEPT
        if triage.mail_class is MailClass.L4:
            await self._newly_severe(row, project, item, triage, now)
        return _Look.RAISED

    async def _newly_severe(
        self, row: ConnectionRow, project: str, item: AskedEmail, triage: Triage, now: datetime
    ) -> None:
        """A fresh email (24 hours) is told to the phone at once; an older one is only shown and logged."""
        if now - item.received_at > ALERT_WITHIN:
            say(self._log, "email_retriage_severe_old", source=row.connector, project=project)
            return
        await tell_owner(self._alert, lambda: self._store.workspace_name(row), row, project, triage)


def _rules_detail(rule_ids: Sequence[str]) -> str:
    """The rule ids that fit one audit detail, comma-separated."""
    shown: list[str] = []
    for rule_id in rule_ids:
        if len(",".join([*shown, rule_id])) > MAX_RULES_DETAIL:
            break
        shown.append(rule_id)
    return ",".join(shown)


class StoreRetriage(StoreTriage):
    """Live triage's store, and re-triage's: each look with its audit entries, in one transaction."""

    def __init__(self, scope: Scoped, ledger: Ledger) -> None:
        super().__init__(scope, ledger)
        self._audits = ledger

    async def asked(self, row: ConnectionRow, limit: int) -> Sequence[AskedEmail]:
        """This mailbox's marked emails, newest first."""
        return await EmailTriageRows(self._here(row)).asked(row.connector, limit)

    async def save_retriage(
        self, row: ConnectionRow, item: AskedEmail, triage: Triage | None, at: datetime
    ) -> bool:
        """Keep the look's class (or that it was taken) with ``email.retriaged`` (``email.escalated`` too)."""
        message_id = item.email.id
        correlation = uuid4()  # the look and its escalation are one event
        after = item.mail_class if triage is None else triage.mail_class.value
        raised = MailClass(after).rank > MailClass(item.mail_class).rank
        confidence = None if triage is None else triage.confidence
        details: dict[str, str | int | bool | None] = {
            "before_class": item.mail_class,
            "mail_class": after,
            "raised": raised,
            "category": item.category if triage is None else triage.category,
            "rules": _rules_detail(item.rule_ids if triage is None else triage.rule_ids),
            "rule_count": len(item.rule_ids if triage is None else triage.rule_ids),
            "model": None if triage is None else triage.model,
            "confidence_pct": None if confidence is None else round(confidence * 100),
        }
        reason = ModelOutcome.FAILED.value if triage is None else triage.outcome.value

        def draft(action: str, shown: dict[str, str | int | bool | None]) -> AuditDraft:
            return AuditDraft(
                at=at, actor=TRIAGE_ACTOR, action=action, outcome=AuditOutcome.INFO, reason_code=reason,
                correlation_id=correlation, project_id=row.project_id, target_ref=f"email:{message_id}",
                details=shown,
            )  # fmt: skip

        audits = [self._audits.chained(draft("email.retriaged", details))]
        found = None
        if triage is not None:
            found = Classification(
                message_id=message_id, mail_class=triage.mail_class.value, category=triage.category,
                rule_ids=triage.rule_ids, model=triage.model, model_outcome=triage.outcome.value,
                confidence=triage.confidence, classified_at=at,
            )  # fmt: skip
            if raised and triage.escalated:
                escalated = {"mail_class": triage.mail_class.value, "category": triage.category}
                audits.append(self._audits.chained(draft("email.escalated", dict(escalated))))
        return await EmailTriageRows(self._here(row)).save_retriage(message_id, found, at, audits)


__all__ = [
    "ALERT_WITHIN",
    "PER_ROUND",
    "RetriageJob",
    "RetriageStore",
    "StoreRetriage",
]
