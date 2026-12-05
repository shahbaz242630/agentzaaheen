"""Identity: the audit entry linking the old ``user:chairman`` to the owner's user id (ADR-042 slice 1).

Migration 0035 made each tenant's owner a user, with the id past approvals
already hold. Old audit entries keep the actor ``user:chairman`` for good
(their hashes depend on it), so the chain itself says, once, that this actor
is now ``user:<uuid>``: action ``identity.owner_linked``, actor
``system:identity``. No name goes in it (names live only in ``users``).

:func:`link_owner` runs at every start-up, from the set-up shared by the
laptop and our server (``tools.laptop_db.set_up``). It writes the entry only
the first time: the store checks for it and writes it under one lock. A fresh
install's owner (made by its first passkey) has no old actor, so nothing is
written for it.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    IDENTITY,
    LEGACY_ACTOR,
    LEGACY_OWNER_ID,
    OWNER_LINKED,
    Database,
    UserRows,
)


async def link_owner(db: Database, tenant_id: UUID, *, now: datetime) -> bool:
    """Write ``identity.owner_linked`` for the tenant if it is not written yet. True if written now."""
    owner = f"user:{LEGACY_OWNER_ID}"
    draft = AuditDraft(
        at=now,
        actor=IDENTITY,
        action=OWNER_LINKED,
        outcome=AuditOutcome.INFO,
        reason_code="identity.owner_is_a_user",
        correlation_id=uuid4(),
        target_ref=owner,
        details={"was": LEGACY_ACTOR, "now": owner},
    )
    linked = await UserRows(db.scoped(tenant_id)).link_legacy_owner(Ledger(db, tenant_id).chained(draft))
    if linked is None:
        return False
    say(get_logger("agentzaaheen.identity"), "identity_owner_linked", actor=owner)
    return True
