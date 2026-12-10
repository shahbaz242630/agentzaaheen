"""Standby start: a restored or rehearsal copy that cannot clash with the live one (ADR-047 slice 1).

A copy of an install (restored from a backup onto a new computer, or a rehearsal
of a move) starts in **standby**: it serves the dashboard and its read-only
checks, but it reads no mailbox, sends nothing to anyone (no email reply, no
phone alert, no Healthchecks ping, no briefing) and runs no timed job. So two
copies can run side by side without both answering the same customers.

Going live is the **owner's** alone, signed with their own passkey for exactly
that (the challenge's purpose names the tenant and the step). Every attempt is
audited (``install.standby``) and logged in plain words. What "going live"
does on this computer (start the held jobs, forget the standby file) is the
caller's ``leave``: this module only decides whether it may happen.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.passkey_approvals import PasskeyApprovals
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database

AUDIT_ACTION = "install.standby"


class StandbyVerdict(StrEnum):
    """How going live ended. Safe to log and show."""

    LIVE = "standby.live"
    NEEDS_PASSKEY = "standby.needs_passkey"  # sign going live with a passkey, then send it again
    PASSKEY_FAILED = "standby.passkey_failed"
    NOT_ALLOWED = "standby.not_allowed"  # only the owner takes a copy out of standby
    ALREADY_LIVE = "standby.already_live"  # this copy is not in standby


def purpose(tenant_id: UUID) -> str:
    """The challenge's purpose: going live on this tenant, so the signature fits no other change."""
    return f"step:standby:{tenant_id}:live"


class StandbyControl:
    """Whether this copy is in standby, and taking it out once the owner's own passkey signed that."""

    def __init__(  # noqa: PLR0913  # the database, the tenant, the passkeys, the time, this copy's switch
        self,
        db: Database,
        tenant_id: UUID,
        *,
        passkeys: PasskeyApprovals,
        clock: Callable[[], datetime],
        is_on: Callable[[], bool],
        leave: Callable[[], Awaitable[None]],
    ) -> None:
        """``is_on`` says whether this copy is in standby now; ``leave`` makes it live (its jobs started)."""
        self._tenant_id = tenant_id
        self._ledger = Ledger(db, tenant_id)
        self._passkeys = passkeys
        self._clock = clock
        self._is_on = is_on
        self._leave = leave

    def may_go_live(self, principal: Principal) -> bool:
        """Whether ``principal`` could take this copy out of standby (the owner, with their passkey)."""
        return may_on_dashboard(principal.role, Operation.LEAVE_STANDBY, self._clock())

    async def options(self, *, principal: Principal) -> dict[str, Any]:
        """Options for the owner's passkey to sign going live; refused when it would be refused anyway."""
        if not self._is_on():
            raise PasskeyError(StandbyVerdict.ALREADY_LIVE.value)
        if not self.may_go_live(principal):
            raise PasskeyError(StandbyVerdict.NOT_ALLOWED.value)
        return await self._passkeys.step_up_options(purpose(self._tenant_id), principal)

    async def go_live(self, credential: dict[str, Any] | None, *, principal: Principal) -> StandbyVerdict:
        """Take this copy out of standby once the owner signed it; audited either way."""
        now = self._clock()
        if not self._is_on():
            return await self._decided(StandbyVerdict.ALREADY_LIVE, now, principal)
        if not self.may_go_live(principal):
            return await self._decided(StandbyVerdict.NOT_ALLOWED, now, principal)
        if credential is None:
            return StandbyVerdict.NEEDS_PASSKEY
        signed_at = await self._passkeys.step_up(purpose(self._tenant_id), credential, by=principal)
        if signed_at is None:
            return await self._decided(StandbyVerdict.PASSKEY_FAILED, now, principal)
        await self._leave()
        return await self._decided(StandbyVerdict.LIVE, now, principal)

    async def _decided(self, verdict: StandbyVerdict, now: datetime, principal: Principal) -> StandbyVerdict:
        say(get_logger("agentzaaheen.standby"), "standby_decided", verdict=verdict.value)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action=AUDIT_ACTION,
                outcome=AuditOutcome.ALLOW if verdict is StandbyVerdict.LIVE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                target_ref="install:standby",
            )
        )
        return verdict
