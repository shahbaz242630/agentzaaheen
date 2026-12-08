"""The owner's word that the tenant has no customer names (migration 0051).

At most one row per tenant, behind the tenant wall. The store keeps what it is
told under the database's checks; whether the owner may say it, whether their
passkey signed it, and whether the name list is really empty is the policy
layer's job. No row means no confirmation (email replies stay held while the
list is empty).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from agentzaaheen.core.store.db import Scoped, require_aware

_GET = """
SELECT key_id, confirmed_by, confirmed_at FROM agentzaaheen.no_customer_names WHERE tenant_id = $1
"""
_PUT = """
INSERT INTO agentzaaheen.no_customer_names (tenant_id, key_id, confirmed_by, confirmed_at, step_up_at)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (tenant_id) DO UPDATE SET
    key_id = EXCLUDED.key_id, confirmed_by = EXCLUDED.confirmed_by,
    confirmed_at = EXCLUDED.confirmed_at, step_up_at = EXCLUDED.step_up_at
"""
_CLEAR = "DELETE FROM agentzaaheen.no_customer_names WHERE tenant_id = $1"


@dataclass(frozen=True)
class NoNamesRow:
    """The owner's confirmation: for which name key, by whom (``user:<uuid>``) and when."""

    key_id: str
    confirmed_by: str
    confirmed_at: datetime


class NoNamesRows:
    """Repository for the tenant's one confirmation row (tenant-level, behind the tenant wall)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def get(self) -> NoNamesRow | None:
        """The confirmation, or ``None`` when the owner never gave it (or took it back)."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_GET, self._tenant)
        return None if record is None else NoNamesRow(**dict(record))

    async def put(self, row: NoNamesRow, *, step_up_at: datetime) -> None:
        """Save the confirmation (the first time, or for a new key), with the signature's time."""
        require_aware(row.confirmed_at, step_up_at)
        async with self._scope.write("the owner's word that there are no customer names") as conn:
            await conn.execute(_PUT, self._tenant, row.key_id, row.confirmed_by, row.confirmed_at, step_up_at)

    async def clear(self) -> bool:
        """Take the confirmation away; ``True`` if there was one."""
        async with self._scope.write("taking back the word that there are no customer names") as conn:
            done = await conn.execute(_CLEAR, self._tenant)
        return str(done) != "DELETE 0"
