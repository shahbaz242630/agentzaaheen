"""A workspace's email triage lists (migration 0047, ADR-045 E3 follow-up).

:class:`EmailSettingsRows` works in the one workspace of its handle (ADR-039):
the VIP senders, the categories the model may call routine (L1) and the
languages handled, who changed them last, when, and when their passkey signed
it (only when that change lowered the ladder). No row means the defaults.

:meth:`~EmailSettingsRows.save` keeps new lists **only if they are still what
the caller judged them against** (compare and swap), with the audit entry, in
one transaction: a change judged "stricter" can never land on lists someone
changed meanwhile, which could make it a riskier one.

VIP addresses are ``customer-pii``: log lines name only the kind of record,
never an address.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import asyncpg

from agentzaaheen.core.sdk.email_triage import TriageSettings
from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.db import Scoped, require_aware, written

_GET = """
SELECT vip_senders, routine_categories, languages, changed_by, changed_at, step_up_at
FROM agentzaaheen.email_triage_settings WHERE tenant_id = $1 AND project_id = $2
"""
# The first lists of a workspace: only while it has none (someone else's first save wins).
_ADD = """
INSERT INTO agentzaaheen.email_triage_settings (tenant_id, project_id, vip_senders, routine_categories,
    languages, changed_by, changed_at, step_up_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT (tenant_id, project_id) DO NOTHING
RETURNING project_id
"""
# New lists only if the kept ones are still those the change was judged against.
_CHANGE = """
UPDATE agentzaaheen.email_triage_settings
SET vip_senders = $3, routine_categories = $4, languages = $5, changed_by = $6, changed_at = $7,
    step_up_at = $8
WHERE tenant_id = $1 AND project_id = $2 AND vip_senders = $9 AND routine_categories = $10 AND languages = $11
RETURNING project_id
"""


def _sorted_once(values: tuple[str, ...]) -> bool:
    return list(values) == sorted(set(values))


@dataclass(frozen=True)
class TriageListsRow:
    """One workspace's kept lists, each sorted with every value once (the database compares them so)."""

    vip_senders: tuple[str, ...]
    routine_categories: tuple[str, ...]
    languages: tuple[str, ...]
    changed_by: str
    changed_at: datetime
    step_up_at: datetime | None = None

    def __post_init__(self) -> None:
        require_aware(self.changed_at, self.step_up_at)
        if not all(_sorted_once(v) for v in (self.vip_senders, self.routine_categories, self.languages)):
            raise ValueError("each list is kept sorted, every value once")

    @property
    def lists(self) -> tuple[list[str], list[str], list[str]]:
        """The three lists as the database takes them."""
        return list(self.vip_senders), list(self.routine_categories), list(self.languages)


def settings_of(row: TriageListsRow | None) -> TriageSettings:
    """The lists triage reads: the kept ones, or the defaults (no VIPs, nothing routine, English)."""
    if row is None:
        return TriageSettings()
    return TriageSettings(
        vip_senders=frozenset(row.vip_senders),
        routine_categories=frozenset(row.routine_categories),
        languages=frozenset(row.languages),
    )


def _row(record: asyncpg.Record) -> TriageListsRow:
    found = dict(record)
    return TriageListsRow(
        vip_senders=tuple(found["vip_senders"]),
        routine_categories=tuple(found["routine_categories"]),
        languages=tuple(found["languages"]),
        changed_by=found["changed_by"],
        changed_at=found["changed_at"],
        step_up_at=found["step_up_at"],
    )


class EmailSettingsRows:
    """The email triage lists of the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def get(self) -> TriageListsRow | None:
        """The kept lists, or ``None`` (the defaults are in use)."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_GET, *self._key)
        return None if record is None else _row(record)

    async def save(
        self, row: TriageListsRow, *, before: TriageListsRow | None, audit: AuditBuild | None = None
    ) -> bool:
        """Keep ``row`` with ``audit`` in one transaction, if the kept lists are still ``before``.

        ``before`` is ``None`` when there were none yet. False, nothing written, if they changed meanwhile.
        """
        values = (*row.lists, row.changed_by, row.changed_at, row.step_up_at)
        async with self._scope.write("a workspace's email triage lists") as conn:
            if before is None:
                kept = await conn.fetchval(_ADD, *self._key, *values)
            else:
                kept = await conn.fetchval(_CHANGE, *self._key, *values, *before.lists)
            if not written(kept):
                return False
            if audit is not None:
                await append_in(conn, self._key[0], audit)
        return True


__all__ = ["EmailSettingsRows", "TriageListsRow", "settings_of"]
