"""Asking the private model to look again at emails it never classified (re-triage, ADR-045 E3, 0056).

Emails the model failed on (``triage.model_failed``) or that were sorted while no private model could
read customer data (``triage.rules_only``) keep the class the rules gave them. Someone may ask for
another look; this only **marks** up to :data:`~agentzaaheen.core.store.email_triage.MAX_ASK` of them
(newest first) in one workspace, and the mailbox reader takes the look after its polls
(``core.runner.email_retriage``), with the same private model and only raising a class.

Who may do what follows the email triage lists (``core.policy.email_settings``), since another look
can only raise classes:

- seeing how many emails wait is a **member's** (``READ_EMAIL_SETTINGS``); a viewer sees nothing;
- asking is an **admin's** (``RAISE_EMAIL_TRIAGE``): no passkey, as with any change that only raises.

Every ask is audited (``email.retriage_asked``, with the count and who asked), in the same transaction
as the marks; a refused ask is audited too. On the server the terminal command
(``python -m tools.email_retriage``) asks as ``system:ops-terminal``: whoever can run commands as the
service there already holds the database. Nothing here reads, drafts or sends an email.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.email_triage import EmailTriageRows

AUDIT_ACTION = "email.retriage_asked"
OPS_ACTOR = "system:ops-terminal"  # the server's terminal command (python -m tools.email_retriage)


class RetriageVerdict(StrEnum):
    """How an ask ended. Safe to log, audit and show."""

    ASKED = "email_retriage.asked"
    NOTHING = "email_retriage.nothing"  # no email here needs another look (nothing marked)
    NOT_ALLOWED = "email_retriage.not_allowed"


@dataclass(frozen=True)
class RetriageView:
    """What a person sees: how many emails the model never classified, and whether they may ask."""

    may_read: bool
    may_ask: bool
    unread: int = 0  # never classified by the model, not asked about yet
    asked: int = 0  # waiting for the reader's look


@dataclass(frozen=True)
class RetriageAsk:
    """An ask's verdict, how many emails it marked, and the counts after it."""

    verdict: RetriageVerdict
    marked: int
    view: RetriageView


class RetriageControl:
    """One tenant's asks for another look, workspace by workspace."""

    def __init__(self, db: Database, tenant_id: UUID, *, clock: Callable[[], datetime]) -> None:
        self._db = db
        self._tenant = tenant_id
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.email")

    def _rows(self, workspace_id: UUID) -> EmailTriageRows:
        return EmailTriageRows(self._db.scoped(self._tenant, workspace_id))

    def _may(self, principal: Principal, operation: Operation, now: datetime) -> bool:
        return authorize(principal.role, operation, Channel.DASHBOARD, step_up_at=None, now=now).allowed

    async def view(self, workspace_id: UUID, principal: Principal) -> RetriageView:
        """The counts for a member or above, and whether this person may ask; nothing for a viewer."""
        now = self._clock()
        if not self._may(principal, Operation.READ_EMAIL_SETTINGS, now):
            return RetriageView(may_read=False, may_ask=False)
        counts = await self._rows(workspace_id).retriage_counts()
        may_ask = self._may(principal, Operation.RAISE_EMAIL_TRIAGE, now)
        return RetriageView(may_read=True, may_ask=may_ask, unread=counts.unread, asked=counts.asked)

    async def ask(self, workspace_id: UUID, principal: Principal) -> RetriageAsk:
        """Mark this workspace's never-classified emails for another look, if ``principal`` may (an admin)."""
        now = self._clock()
        if not self._may(principal, Operation.RAISE_EMAIL_TRIAGE, now):
            verdict = RetriageVerdict.NOT_ALLOWED
            await self._ledger.record(self._draft(workspace_id, verdict, 0, principal.actor, now))
            self._said(workspace_id, verdict, 0, principal.actor)
            return RetriageAsk(verdict, 0, await self.view(workspace_id, principal))
        marked = await self.ask_as(workspace_id, principal.actor)
        verdict = RetriageVerdict.ASKED if marked else RetriageVerdict.NOTHING
        return RetriageAsk(verdict, marked, await self.view(workspace_id, principal))

    async def ask_as(self, workspace_id: UUID, actor: str) -> int:
        """Mark the emails as ``actor`` (a person checked by :meth:`ask`, or :data:`OPS_ACTOR`); how many."""
        now = self._clock()

        def audit(count: int) -> AuditBuild:
            verdict = RetriageVerdict.ASKED if count else RetriageVerdict.NOTHING
            return self._ledger.chained(self._draft(workspace_id, verdict, count, actor, now))

        marked = await self._rows(workspace_id).ask_retriage(now, audit)
        verdict = RetriageVerdict.ASKED if marked else RetriageVerdict.NOTHING
        self._said(workspace_id, verdict, marked, actor)
        return marked

    def _said(self, workspace_id: UUID, verdict: RetriageVerdict, count: int, actor: str) -> None:
        say(self._log, "email_retriage_asked", actor=actor, count=count, project_id=str(workspace_id),
            verdict=verdict.value)  # fmt: skip

    def _draft(
        self, workspace_id: UUID, verdict: RetriageVerdict, count: int, actor: str, now: datetime
    ) -> AuditDraft:
        return AuditDraft(
            at=now,
            actor=actor,
            action=AUDIT_ACTION,
            outcome=AuditOutcome.DENY if verdict is RetriageVerdict.NOT_ALLOWED else AuditOutcome.ALLOW,
            reason_code=verdict.value,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref="email:retriage",
            details={"verdict": verdict.value, "count": count},
        )


__all__ = [
    "AUDIT_ACTION",
    "OPS_ACTOR",
    "RetriageAsk",
    "RetriageControl",
    "RetriageVerdict",
    "RetriageView",
]
