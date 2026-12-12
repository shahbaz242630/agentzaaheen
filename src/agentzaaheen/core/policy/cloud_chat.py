"""Saying yes to a cloud model in the chat: a one-time notice, read and accepted (V1-REVIEW 7, ADR-048).

The chat runs on our own model by default (ADR-023). Before its first question
goes to Claude (Anthropic) or GPT (OpenAI), the chat shows a plain notice: the
questions typed and the project facts shown go to that company. Pressing
"I understand" is the owner's opt-in for that provider (ADR-023, ADR-033): it is
written to the audit log, and from then on that provider's model may answer in
every chat of this install. Each provider is agreed to on its own.

Only someone who may save a key (an owner or admin, Operation ``SAVE_KEY``) may
accept it, since it decides where the company's words go. A refusal is audited
under its own action, so it never undoes an earlier yes.

The yes is the audit row itself (append-only and hash-chained): nothing else
holds it, so it cannot be changed quietly. Customer data still never goes:
every cloud call passes the gateway's customer-data check first (ADR-SEC-001).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import AuditRows, Database

REFUSED_ACTION = "cloud_chat.notice_refused"


class Provider(StrEnum):
    """The company a cloud model in the chat belongs to."""

    ANTHROPIC = "anthropic"
    OPENAI = "openai"


class NoticeVerdict(StrEnum):
    """How accepting the notice ended. Safe to log and show."""

    ACCEPTED = "cloud_chat.accepted"
    NOT_ALLOWED = "cloud_chat.not_allowed"  # this person's role may not decide where the company's words go


def accepted_action(provider: Provider) -> str:
    """The audit action that records the yes for ``provider`` (``cloud_chat.anthropic_accepted``)."""
    return f"cloud_chat.{provider.value}_accepted"


class CloudChatConsent:
    """Whether the notice for each provider was accepted, and accepting it. As the person acting."""

    def __init__(
        self, db: Database, tenant_id: UUID, workspace_id: UUID, *, clock: Callable[[], datetime]
    ) -> None:
        self._tenant = db.scoped(tenant_id)
        self._ledger = Ledger(db, tenant_id)
        self._workspace = workspace_id
        self._clock = clock

    async def accepted(self, provider: Provider) -> bool:
        """Whether someone allowed to has accepted the notice for ``provider`` (read from the audit log)."""
        row = await AuditRows(self._tenant).newest(self._workspace, accepted_action(provider))
        return row is not None

    async def accept(self, provider: Provider, *, principal: Principal) -> NoticeVerdict:
        """Record that ``principal`` read the notice and said yes for ``provider``; audited either way."""
        now = self._clock()
        allowed = may_on_dashboard(principal.role, Operation.SAVE_KEY, now)
        verdict = NoticeVerdict.ACCEPTED if allowed else NoticeVerdict.NOT_ALLOWED
        say(get_logger("agentzaaheen.cloud_chat"), "cloud_chat_notice_decided", provider=provider.value,
            verdict=verdict.value)  # fmt: skip
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action=accepted_action(provider) if allowed else REFUSED_ACTION,
                outcome=AuditOutcome.ALLOW if allowed else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=self._workspace,
                target_ref=f"cloud_chat:{provider.value}",
            )
        )
        return verdict
