"""Email triage: after each poll, every new email is put on the escalation ladder (ADR-045 slice E3).

For each live mailbox, after the reader's poll, :class:`TriageJob` takes up to
:data:`PER_ROUND` emails that have no class yet (oldest first) and, for each:

1. **The code rules** (``core.sdk.email_triage.rule_verdict``): loop signs (L0),
   severe words, attachments, text addressed to the AI, failed SPF/DKIM/DMARC
   (L4), VIP, urgent words, long threads, a Reply-To that differs, another
   language (L3). The VIP senders, routine categories and languages are the
   workspace's own email settings (0047), read at each round.
2. **The local model**, only when one may read customer data
   (``policy.model_routes.data_allowed``; the wiring decides and hands in a
   :class:`ModelClassifier` or nothing). The email goes inside an untrusted
   block; the answer must be exactly the schema. A failure, a timeout, a bad
   answer or low confidence is **L3**. With no private model: rules only, and
   anything no rule matched is **L3** (fail closed).
3. **The class is kept** with its audit entries in one transaction:
   ``email.classified`` (the email's reference, class, rule ids, model,
   confidence) and, for L3 and L4, ``email.escalated``. No words of the email
   reach the audit chain or the logs.
4. **L4 alerts the owner at once** by ntfy with no content: "Severe email waiting
   in <workspace>: <category>", the category in our own fixed words. A class is
   kept once per email, so the alert is sent once per email (never repeated,
   even when it failed: the briefing and the dashboard still count it).

This job never drafts and never sends an email.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.llm_gateway import ChatModel
from agentzaaheen.core.llm_gateway.email_triage import MAX_ANSWER_TOKENS, read_answer, triage_messages
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.sdk.email_triage import (
    RULES_ONLY,
    MailClass,
    MailFacts,
    ModelOutcome,
    ModelVerdict,
    Triage,
    TriageSettings,
    alert_category,
    final_class,
    rule_verdict,
)
from agentzaaheen.core.store import ConnectionRow, Scoped, WorkspaceRows
from agentzaaheen.core.store.email import Mailboxes
from agentzaaheen.core.store.email_settings import EmailSettingsRows, settings_of
from agentzaaheen.core.store.email_triage import Classification, EmailTriageRows, WaitingEmail

PER_ROUND = 20  # emails classified per mailbox per poll (a CPU model reads slowly; the rest wait)
MODEL_TIMEOUT_S = 90.0
TRIAGE_ACTOR = "system:email-triage"
ALERT_TITLE = "Severe email waiting"
MAX_RULES_DETAIL = 200  # characters of rule ids in one audit detail (the rest are counted)

Alert = Callable[[str, str], Awaitable[None]]  # title, message: sends to the owner's phone, or raises


class Classifier(Protocol):
    """The local model's half (:class:`ModelClassifier` in real use)."""

    @property
    def label(self) -> str:
        """The model host's label, as records keep it."""
        ...

    async def classify(self, ref: UUID, subject: str, body: str | None) -> ModelVerdict | None:
        """The model's checked answer, or ``None`` when it failed in any way."""
        ...


class ModelClassifier:
    """Asks a private model host for one email's class; any failure is ``None`` (the ladder makes it L3)."""

    def __init__(self, model: ChatModel, label: str, *, timeout_s: float = MODEL_TIMEOUT_S) -> None:
        self._model = model
        self._label = label
        self._timeout_s = timeout_s

    @property
    def label(self) -> str:
        """The host's label."""
        return self._label

    async def classify(self, ref: UUID, subject: str, body: str | None) -> ModelVerdict | None:
        """One email's class from the model, inside an untrusted block; ``None`` on any failure."""
        messages = triage_messages(ref, subject, body)
        try:
            async with asyncio.timeout(self._timeout_s):
                answer = await self._model.chat(messages, max_tokens=MAX_ANSWER_TOKENS, temperature=0.0)
        except Exception:  # noqa: BLE001  # a model that fails or is slow only raises the class (fail closed)
            return None
        return read_answer(answer)


class TriageStore(Protocol):
    """What triage reads and keeps (:class:`StoreTriage` in real use)."""

    async def waiting(self, row: ConnectionRow, limit: int) -> Sequence[WaitingEmail]:
        """Emails of this mailbox with no class yet, oldest first."""
        ...

    async def own_address(self, row: ConnectionRow) -> str | None:
        """The connected mailbox's own address (its own sends are L0)."""
        ...

    async def settings(self, row: ConnectionRow) -> TriageSettings:
        """The workspace's lists: VIP senders, routine categories, languages (the defaults if none)."""
        ...

    async def workspace_name(self, row: ConnectionRow) -> str:
        """The workspace's name, for the owner's alert."""
        ...

    async def save(self, row: ConnectionRow, message_id: UUID, triage: Triage, at: datetime) -> bool:
        """Keep the class with its audit entries; False if the email already had one."""
        ...


def facts_of(item: WaitingEmail) -> MailFacts:
    """What the rules read about one waiting email."""
    return MailFacts(
        sender=item.sender,
        subject=item.subject,
        body=item.body,
        attachments=item.attachments,
        spf=item.spf,
        dkim=item.dkim,
        dmarc=item.dmarc,
        auto_submitted=item.auto_submitted,
        list_id=item.list_id,
        precedence=item.precedence,
        thread_position=item.thread_position,
        reply_to=item.reply_to,
        reply_to_flag=item.reply_to_flag,
    )


def alert_text(workspace: str, triage: Triage) -> str:
    """The owner's severe alert: the workspace and the category in fixed words, nothing from the email."""
    return f"Severe email waiting in {workspace}: {alert_category(triage)}"


class TriageJob:
    """Classifies a mailbox's new emails after each poll; alerts the owner for L4."""

    def __init__(  # the store, the model (or none), the phone (or none), the time, how many per round
        self,
        store: TriageStore,
        classifier: Classifier | None,
        alert: Alert | None,
        *,
        clock: Callable[[], datetime],
        per_round: int = PER_ROUND,
    ) -> None:
        self._store = store
        self._classifier = classifier
        self._alert = alert
        self._clock = clock
        self._per_round = per_round
        self._log = get_logger("agentzaaheen.email")

    async def round(self, row: ConnectionRow, project: str) -> int:
        """Classify up to :data:`PER_ROUND` waiting emails of one mailbox; how many got a class now."""
        items = await self._store.waiting(row, self._per_round)
        if not items:
            return 0
        own = await self._store.own_address(row)
        lists = await self._store.settings(row)
        settings = replace(lists, own_addresses=frozenset({own}) if own else frozenset())
        label = RULES_ONLY if self._classifier is None else self._classifier.label
        kept = escalated = failed = 0
        for item in items:
            triage = await self._classify(item, settings)
            failed += triage.outcome in {ModelOutcome.FAILED, ModelOutcome.LOW_CONFIDENCE}
            if not await self._store.save(row, item.id, triage, self._clock()):
                continue  # classified meanwhile: its alert, if any, was already sent
            kept += 1
            escalated += triage.escalated
            if triage.mail_class is MailClass.L4:
                await self._severe(row, project, triage)
        say(self._log, "email_triaged", source=row.connector, project=project, count=kept, entries=escalated,
            failing=failed, model=label)  # fmt: skip
        return kept

    async def _classify(self, item: WaitingEmail, settings: TriageSettings) -> Triage:
        rules = rule_verdict(facts_of(item), settings)
        if self._classifier is None:
            return final_class(
                rules, None, outcome=ModelOutcome.NO_MODEL, label=RULES_ONLY, settings=settings
            )
        verdict = await self._classifier.classify(item.id, item.subject, item.body)
        outcome = ModelOutcome.FAILED if verdict is None else ModelOutcome.ANSWERED
        return final_class(rules, verdict, outcome=outcome, label=self._classifier.label, settings=settings)

    async def _severe(self, row: ConnectionRow, project: str, triage: Triage) -> None:
        """Tell the owner at once, with no content; a failure is logged, never retried."""
        if self._alert is None:
            say(self._log, "email_severe_not_alerted", source=row.connector, project=project,
                code="briefing.no_topic")  # fmt: skip
            return
        try:
            await self._alert(ALERT_TITLE, alert_text(await self._store.workspace_name(row), triage))
        except SourceError as exc:
            say(self._log, "email_severe_not_alerted", source=row.connector, project=project,
                code=exc.reason_code)  # fmt: skip
            return
        say(self._log, "email_severe_alerted", source=row.connector, project=project)


def _rules_detail(rule_ids: Sequence[str]) -> str:
    """The rule ids that fit one audit detail, comma-separated (all of them are in the class row)."""
    shown: list[str] = []
    for rule_id in rule_ids:
        if len(",".join([*shown, rule_id])) > MAX_RULES_DETAIL:
            break
        shown.append(rule_id)
    return ",".join(shown)


class StoreTriage:
    """Triage's store: each workspace behind its own wall (ADR-039), audits in the same transaction."""

    def __init__(self, scope: Scoped, ledger: Ledger) -> None:
        self._scope = scope
        self._ledger = ledger

    def _here(self, row: ConnectionRow) -> Scoped:
        return self._scope.within(row.project_id)

    async def waiting(self, row: ConnectionRow, limit: int) -> Sequence[WaitingEmail]:
        """Emails of this mailbox with no class yet."""
        return await EmailTriageRows(self._here(row)).waiting(row.connector, limit)

    async def own_address(self, row: ConnectionRow) -> str | None:
        """The mailbox's own address."""
        mailbox = await Mailboxes(self._here(row)).get(row.connector)
        return None if mailbox is None else mailbox.address

    async def settings(self, row: ConnectionRow) -> TriageSettings:
        """The workspace's lists, read at each round (a change counts from the next poll)."""
        return settings_of(await EmailSettingsRows(self._here(row)).get())

    async def workspace_name(self, row: ConnectionRow) -> str:
        """The workspace's name ("a project" if it is no longer active)."""
        found = {w.workspace_id: w.name for w in await WorkspaceRows(self._scope).workspaces()}
        return found.get(row.project_id, "a project")

    async def save(self, row: ConnectionRow, message_id: UUID, triage: Triage, at: datetime) -> bool:
        """Keep the class, ``email.classified`` and (L3, L4) ``email.escalated``, in one transaction."""
        found = Classification(
            message_id=message_id, mail_class=triage.mail_class.value, category=triage.category,
            rule_ids=triage.rule_ids, model=triage.model, model_outcome=triage.outcome.value,
            confidence=triage.confidence, classified_at=at,
        )  # fmt: skip
        details: dict[str, str | int | bool | None] = {
            "mail_class": triage.mail_class.value,
            "category": triage.category,
            "rules": _rules_detail(triage.rule_ids),
            "rule_count": len(triage.rule_ids),
            "model": triage.model,
            "confidence_pct": None if triage.confidence is None else round(triage.confidence * 100),
        }
        correlation = uuid4()  # the class and its escalation are one event

        def draft(action: str, shown: dict[str, str | int | bool | None]) -> AuditDraft:
            return AuditDraft(
                at=at, actor=TRIAGE_ACTOR, action=action, outcome=AuditOutcome.INFO,
                reason_code=triage.outcome.value, correlation_id=correlation, project_id=row.project_id,
                target_ref=f"email:{message_id}", details=shown,
            )  # fmt: skip

        audits = [self._ledger.chained(draft("email.classified", details))]
        if triage.escalated:
            escalated = {"mail_class": triage.mail_class.value, "category": triage.category}
            audits.append(self._ledger.chained(draft("email.escalated", dict(escalated))))
        return await EmailTriageRows(self._here(row)).save(found, audits)


__all__ = [
    "ALERT_TITLE",
    "PER_ROUND",
    "Alert",
    "Classifier",
    "ModelClassifier",
    "StoreTriage",
    "TriageJob",
    "TriageStore",
    "alert_text",
    "facts_of",
]
