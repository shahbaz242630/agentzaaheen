"""A recovery's audit entry for store tests (ADR-042 slice 3): what ``PasskeyRows.recover`` writes with it."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.store import IDENTITY, AuditRow, Database, PasskeyRow, PasskeyRows, Recovered

AT = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


def recovery_audit(
    db: Database, tenant: UUID
) -> Callable[[UUID, int], Callable[[AuditRow | None], AuditRow]]:
    """The ``identity.recovered`` entry, as the policy layer builds it once the owner is known."""

    def build(owner: UUID, revoked: int) -> Callable[[AuditRow | None], AuditRow]:
        return Ledger(db, tenant).chained(
            AuditDraft(
                at=AT,
                actor=IDENTITY,
                action="identity.recovered",
                outcome=AuditOutcome.INFO,
                reason_code="identity.start_up_code",
                correlation_id=uuid4(),
                target_ref=f"user:{owner}",
                details={"revoked": revoked},
            )
        )

    return build


async def recover(
    db: Database, tenant: UUID, row: PasskeyRow, owner: UUID | None = None, *, revoke_others: bool = True
) -> Recovered | None:
    """``PasskeyRows.recover`` for the tenant's (first) owner, with its audit entry."""
    rows = PasskeyRows(db.scoped(tenant))
    return await rows.recover(row, owner, revoke_others=revoke_others, audit=recovery_audit(db, tenant))
