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
   block; the answer must be exactly the schema. Low confidence is **L3**. A
   failure (an error, a timeout, an answer not in the schema) is logged with
   its kind and code (never the email or the answer) and the email is **left
   unclassified for the next round**, up to :data:`MODEL_ATTEMPTS` tries in
   all; then it is kept as **L3** (``triage.model_failed``). An email the rules
   already made **L4** is never held back: its first failure keeps it at once
   (and alerts). With no private model: rules only, and anything no rule
   matched is **L3** (fail closed). A failed model can only raise a class.
3. **The class is kept** with its audit entries in one transaction:
   ``email.classified`` (the email's reference, class, rule ids, model,
   confidence) and, for L3 and L4, ``email.escalated``. No words of the email
   reach the audit chain or the logs.
4. **L4 alerts the owner at once** by ntfy with no content: "Severe email waiting
   in <workspace>: <category>", the category in our own fixed words. A class is
   kept once per email, so the alert is sent once per email (never repeated,
   even when it failed: the briefing and the dashboard still count it).

Each round handles the emails the rules made L4 first, and stops asking the
model after :data:`ROUND_BUDGET_S` (the rest wait for the next poll), so one
slow model never holds up reading the mailboxes for long. Only when no new
email is left waiting and the round has time left does it hand that time to
``leftover`` (re-triage, ``core.runner.email_retriage``): another look at the
emails someone asked about, so asking never slows the new mail down. The tries are counted
in memory by the job (one per process): a restart starts every email's count
again, which at worst asks the model a few more times.

This job never drafts and never sends an email.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.llm_gateway import ChatModel
from agentzaaheen.core.llm_gateway.email_triage import MAX_ANSWER_TOKENS, checked_answer, triage_messages
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.sdk.email_triage import (
    RULES_ONLY,
    MailClass,
    MailFacts,
    ModelOutcome,
    ModelVerdict,
    RuleVerdict,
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
# One email's class from a CPU-only model shared with chat and meaning search (36 s on average, 85 s at
# worst on 9 Dec 2026): a background job nobody waits on, so it may take its time.
MODEL_TIMEOUT_S = 300.0
MODEL_ATTEMPTS = 3  # rounds in which the model may fail on one email before it is kept as L3
ROUND_BUDGET_S = 900.0  # model time per mailbox round; the emails not reached wait for the next poll
LEFTOVER_S = 300.0  # at most this much of a round's spare time goes to re-triage (one model timeout)
TIMED_OUT = "triage.timeout"  # our own deadline for one email passed
DATA_CLOSED = "triage.data_closed"  # the host may not read customer data now (the model was not asked)
_NET_TIMEOUT = "net.timeout"  # core.net's NetErrorCode.TIMEOUT, read through the SDK's SourceError
TRIAGE_ACTOR = "system:email-triage"
ALERT_TITLE = "Severe email waiting"
MAX_RULES_DETAIL = 200  # characters of rule ids in one audit detail (the rest are counted)

Alert = Callable[[str, str], Awaitable[None]]  # title, message: sends to the owner's phone, or raises
FailureKind = Literal["timeout", "error", "bad_answer", "closed"]


@dataclass(frozen=True)
class ModelFailure:
    """Why the model gave no class: a kind and a code, never the email's or the answer's words.

    ``code`` is a reason code (``net.timeout``, ``triage.answer_not_json``) or, for an error with
    none, the exception's class name; ``chars`` is a bad answer's length (a cut answer is long).
    """

    kind: FailureKind
    code: str
    chars: int | None = None


class Leftover(Protocol):
    """What may use a round's spare model time (``core.runner.email_retriage.RetriageJob``)."""

    async def round(self, row: ConnectionRow, project: str, *, budget_s: float) -> int:
        """Use at most about ``budget_s`` of model time on this mailbox; how many emails it finished."""
        ...


class Classifier(Protocol):
    """The local model's half (:class:`ModelClassifier` in real use)."""

    @property
    def label(self) -> str:
        """The model host's label, as records keep it."""
        ...

    async def classify(self, ref: UUID, subject: str, body: str | None) -> ModelVerdict | ModelFailure:
        """The model's checked answer, or why there is none."""
        ...


class ModelClassifier:
    """Asks a private model host for one email's class; any failure is a :class:`ModelFailure`."""

    def __init__(self, model: ChatModel, label: str, *, timeout_s: float = MODEL_TIMEOUT_S) -> None:
        self._model = model
        self._label = label
        self._timeout_s = timeout_s

    @property
    def label(self) -> str:
        """The host's label."""
        return self._label

    async def classify(self, ref: UUID, subject: str, body: str | None) -> ModelVerdict | ModelFailure:
        """One email's class from the model, inside an untrusted block; on any failure, why."""
        messages = triage_messages(ref, subject, body)
        try:
            async with asyncio.timeout(self._timeout_s):
                answer = await self._model.chat(messages, max_tokens=MAX_ANSWER_TOKENS, temperature=0.0)
        except TimeoutError:
            return ModelFailure("timeout", TIMED_OUT)
        except SourceError as exc:  # the model client's NetError: its reason code says why
            return ModelFailure("timeout" if exc.reason_code == _NET_TIMEOUT else "error", exc.reason_code)
        except Exception as exc:  # noqa: BLE001  # any other failure only raises the class; its name is logged
            return ModelFailure("error", type(exc).__name__)
        checked = checked_answer(answer)
        if isinstance(checked, ModelVerdict):
            return checked
        return ModelFailure("bad_answer", checked, chars=len(answer))


class TriageStore(Protocol):
    """What triage reads and keeps (:class:`StoreTriage` in real use)."""

    async def waiting(self, row: ConnectionRow, limit: int) -> Sequence[WaitingEmail]:
        """Emails of this mailbox with no class yet, oldest first."""
        ...

    async def own_addresses(self, row: ConnectionRow) -> frozenset[str]:
        """The connection's own addresses: its mailbox's and its shared ones' (their own sends are L0)."""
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


async def tell_owner(
    alert: Alert | None, workspace_name: Callable[[], Awaitable[str]], row: ConnectionRow, project: str,
    triage: Triage,
) -> None:  # fmt: skip
    """Tell the owner's phone about a severe email at once, with no content; a failure is only logged."""
    log = get_logger("agentzaaheen.email")
    if alert is None:
        say(log, "email_severe_not_alerted", source=row.connector, project=project, code="briefing.no_topic")
        return
    try:
        await alert(ALERT_TITLE, alert_text(await workspace_name(), triage))
    except SourceError as exc:
        say(log, "email_severe_not_alerted", source=row.connector, project=project, code=exc.reason_code)
        return
    say(log, "email_severe_alerted", source=row.connector, project=project)


class TriageJob:
    """Classifies a mailbox's new emails after each poll; alerts the owner for L4."""

    def __init__(  # noqa: PLR0913  # the store, the model (or none), the phone (or none), then the timing
        self,
        store: TriageStore,
        classifier: Classifier | None,
        alert: Alert | None,
        *,
        clock: Callable[[], datetime],
        per_round: int = PER_ROUND,
        budget_s: float = ROUND_BUDGET_S,
        monotonic: Callable[[], float] = time.monotonic,
        leftover: Leftover | None = None,
    ) -> None:
        self._leftover = leftover  # re-triage: only the time new mail did not need
        self._store = store
        self._classifier = classifier
        self._alert = alert
        self._clock = clock
        self._per_round = per_round
        self._budget_s = budget_s
        self._monotonic = monotonic
        self._tries: dict[UUID, int] = {}  # email -> failed model tries so far (cleared once it has a class)
        self._log = get_logger("agentzaaheen.email")

    async def round(self, row: ConnectionRow, project: str) -> int:
        """Classify up to :data:`PER_ROUND` waiting emails of one mailbox; how many got a class now.

        With ``leftover``, the round's spare time then goes to it, but only when no new email was left
        waiting (a full batch may mean more are waiting: then nothing is handed on).
        """
        started = self._monotonic()
        items = await self._store.waiting(row, self._per_round)
        kept, later = (await self._classify_all(row, project, items, started)) if items else (0, 0)
        if self._leftover is not None and later == 0 and len(items) < self._per_round:
            spare = self._budget_s - (self._monotonic() - started)
            if spare > 0:
                await self._leftover.round(row, project, budget_s=min(spare, LEFTOVER_S))
        return kept

    async def _classify_all(
        self, row: ConnectionRow, project: str, items: Sequence[WaitingEmail], started: float
    ) -> tuple[int, int]:
        """Classify ``items`` within the round's time; how many got a class, and how many wait."""
        own = await self._store.own_addresses(row)
        lists = await self._store.settings(row)
        settings = replace(lists, own_addresses=own)
        label = RULES_ONLY if self._classifier is None else self._classifier.label
        ruled = [(item, rule_verdict(facts_of(item), settings)) for item in items]
        # severe first (mail that needs no reply is never severe); else oldest first
        ruled.sort(key=lambda pair: pair[1].mail_class is not MailClass.L4 or pair[1].no_reply_needed)
        kept = escalated = failed = later = 0
        for item, rules in ruled:
            late = self._monotonic() - started >= self._budget_s
            triage = await self._classify(item, rules, settings, (row, project), late=late)
            if triage is None:
                later += 1  # the model failed with tries left, or the round's time is up: next poll
                continue
            failed += triage.outcome in {ModelOutcome.FAILED, ModelOutcome.LOW_CONFIDENCE}
            if not await self._store.save(row, item.id, triage, self._clock()):
                continue  # classified meanwhile: its alert, if any, was already sent
            kept += 1
            escalated += triage.escalated
            if triage.mail_class is MailClass.L4:
                await self._severe(row, project, triage)
        say(self._log, "email_triaged", source=row.connector, project=project, count=kept, entries=escalated,
            failing=failed, skipped=later, model=label)  # fmt: skip
        return kept, later

    async def _classify(  # the email, what the rules found, the lists, where it is, the round's time is up
        self,
        item: WaitingEmail,
        rules: RuleVerdict,
        settings: TriageSettings,
        where: tuple[ConnectionRow, str],
        *,
        late: bool,
    ) -> Triage | None:
        """The email's class, or ``None`` when it waits for the next round (never one the rules made L4).

        List mail (unless a sender check failed and DMARC did not pass), and automated mail no severe
        rule fired on, is L0 whatever the model says, so the model is not asked about it.
        """
        if self._classifier is None or rules.no_reply_needed:
            return final_class(
                rules, None, outcome=ModelOutcome.NO_MODEL, label=RULES_ONLY, settings=settings
            )
        severe = rules.mail_class is MailClass.L4
        if late and not severe:
            return None
        label = self._classifier.label
        answer = await self._classifier.classify(item.id, item.subject, item.body)
        if isinstance(answer, ModelVerdict):
            self._tries.pop(item.id, None)
            return final_class(rules, answer, outcome=ModelOutcome.ANSWERED, label=label, settings=settings)
        tries = self._tries.pop(item.id, 0) + 1
        row, project = where
        if tries < MODEL_ATTEMPTS and not severe:
            self._tries[item.id] = tries
            say(self._log, "email_model_failed", source=row.connector, project=project, model=label,
                kind=answer.kind, code=answer.code, chars=answer.chars, attempt=tries)  # fmt: skip
            return None
        say(self._log, "email_model_gave_up", source=row.connector, project=project, model=label,
            kind=answer.kind, code=answer.code, chars=answer.chars, attempt=tries,
            reason="the rules already found it severe" if severe else "no tries left")  # fmt: skip
        return final_class(rules, None, outcome=ModelOutcome.FAILED, label=label, settings=settings)

    async def _severe(self, row: ConnectionRow, project: str, triage: Triage) -> None:
        """Tell the owner at once, with no content; a failure is logged, never retried."""
        await tell_owner(self._alert, lambda: self._store.workspace_name(row), row, project, triage)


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

    async def own_addresses(self, row: ConnectionRow) -> frozenset[str]:
        """The mailbox's own address and its shared mailboxes' (ADR-SEC-020)."""
        return await Mailboxes(self._here(row)).addresses_of(row.connector)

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
    "DATA_CLOSED",
    "LEFTOVER_S",
    "MODEL_ATTEMPTS",
    "MODEL_TIMEOUT_S",
    "PER_ROUND",
    "ROUND_BUDGET_S",
    "TIMED_OUT",
    "Alert",
    "Classifier",
    "FailureKind",
    "Leftover",
    "ModelClassifier",
    "ModelFailure",
    "StoreTriage",
    "TriageJob",
    "TriageStore",
    "alert_text",
    "facts_of",
    "tell_owner",
]
