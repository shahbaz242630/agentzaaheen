"""Saying which project a shared account's item belongs to (migration 0071, 20 Dec 2026).

One Healthchecks project often holds the checks of every product; the app matches each check to its
project by itself (``core.sdk.shared``: a tag, else a name). A check it cannot match (or matches twice)
is listed for the owner on Customize, Connectors, with a "Belongs to" choice. Choosing a project, or
clearing the choice, is an **owner's settings change**, like any other:

- only a role that may edit the tenant's settings (``EDIT_TENANT_SETTINGS``: the owner) may do it;
- it is signed with their own passkey for exactly that item and project: the challenge's purpose is
  ``step:assign:{tenant}:{connector}:{hash of item key and project}``, so the signature fits no other;
- the item must be one the newest read found (``known``), and the project one of the tenant's active
  workspaces;
- every save and refusal is audited (``settings.assignment``: the connector and the item's key, never its
  name) and said in plain words; a saved change is read again at once (``on_change``), so each
  project's card is right straight away.

Moving an item clears it from every other workspace first (:class:`~agentzaaheen.core.store.AllAssignments`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Collection
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.shared import ITEM_KEY
from agentzaaheen.core.store import AllAssignments, Assigned, Database, WorkspaceRows

_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell two choices apart
_CONNECTOR = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_KEY = re.compile(ITEM_KEY)

# The keys of the items the newest reads of a connector found (``ConnectorManager.items_of``).
Known = Callable[[str], Collection[str]]
OnChange = Callable[[str], Awaitable[None]]


class AssignVerdict(StrEnum):
    """How saving an item's project ended. Safe to log, audit and show."""

    SAVED = "assign.saved"
    NEEDS_PASSKEY = "assign.needs_passkey"  # sign exactly this choice with a passkey, then send it again
    PASSKEY_FAILED = "assign.passkey_failed"
    NOT_ALLOWED = "assign.not_allowed"  # only the owner says which project an item belongs to
    BAD_ITEM = "assign.bad_item"  # not a connector or an item key at all
    UNKNOWN_ITEM = "assign.unknown_item"  # the newest read did not find this item
    UNKNOWN_PROJECT = "assign.unknown_project"  # not one of the tenant's active projects


def purpose(tenant_id: UUID, connector: str, key: str, slug: str | None) -> str:
    """The challenge's purpose: exactly this item and project (or none), so its signature fits no other."""
    digest = hashlib.sha256(f"{key}\n{slug or ''}".encode()).hexdigest()[:_HASH_CHARS]
    return f"step:assign:{tenant_id}:{connector}:{digest}"


class AssignmentControl:
    """Say which project an item belongs to (or clear it), once the owner's own passkey signed that choice."""

    def __init__(  # noqa: PLR0913  # the database, the tenant, then the passkeys, the time and what to call
        self,
        db: Database,
        tenant_id: UUID,
        *,
        passkeys: StepUp,
        clock: Callable[[], datetime],
        known: Known | None = None,
        on_change: OnChange | None = None,
    ) -> None:
        self._tenant_id = tenant_id
        self._scope = db.scoped(tenant_id)
        self._ledger = Ledger(db, tenant_id)
        self._passkeys = passkeys
        self._clock = clock
        self._known = known
        self._on_change = on_change

    async def _problem(
        self, connector: str, key: str, slug: str | None
    ) -> tuple[AssignVerdict | None, UUID | None]:
        """Why this choice cannot be made (``None`` if it can), and the chosen workspace's id."""
        if _CONNECTOR.fullmatch(connector) is None or _KEY.fullmatch(key) is None:
            return AssignVerdict.BAD_ITEM, None
        if self._known is not None and key not in self._known(connector):
            return AssignVerdict.UNKNOWN_ITEM, None
        if slug is None:
            return None, None
        found = {w.slug: w.workspace_id for w in await WorkspaceRows(self._scope).workspaces()}
        if slug not in found:
            return AssignVerdict.UNKNOWN_PROJECT, None
        return None, found[slug]

    async def options(
        self, connector: str, key: str, slug: str | None, *, principal: Principal
    ) -> dict[str, object]:
        """Options for the owner's passkey to sign exactly this choice; refused if it cannot be made."""
        if not may_on_dashboard(principal.role, Operation.EDIT_TENANT_SETTINGS, self._clock()):
            raise PasskeyError(AssignVerdict.NOT_ALLOWED.value)
        problem, _ = await self._problem(connector, key, slug)
        if problem is not None:
            raise PasskeyError(problem.value)
        return await self._passkeys.step_up_options(purpose(self._tenant_id, connector, key, slug))

    async def save(
        self,
        connector: str,
        key: str,
        slug: str | None,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> AssignVerdict:
        """The item belongs to ``slug`` from now on (``None``: clear the choice), once the owner signed it."""
        now = self._clock()
        if not may_on_dashboard(principal.role, Operation.EDIT_TENANT_SETTINGS, now):
            return await self._decided(AssignVerdict.NOT_ALLOWED, now, principal, (connector, key, slug))
        problem, workspace_id = await self._problem(connector, key, slug)
        if problem is not None:
            return await self._decided(problem, now, principal, (connector, key, slug))
        if credential is None:
            return AssignVerdict.NEEDS_PASSKEY
        signed_at = await self._passkeys.step_up(
            purpose(self._tenant_id, connector, key, slug), credential, by=principal
        )
        if signed_at is None:
            return await self._decided(AssignVerdict.PASSKEY_FAILED, now, principal, (connector, key, slug))
        assigned = Assigned(by=principal.actor, at=now, step_up_at=signed_at)
        await AllAssignments(self._scope).move(connector, key, workspace_id, assigned)
        verdict = await self._decided(AssignVerdict.SAVED, now, principal, (connector, key, slug))
        if self._on_change is not None:
            await self._on_change(connector)
        return verdict

    async def _decided(
        self, verdict: AssignVerdict, now: datetime, principal: Principal, choice: tuple[str, str, str | None]
    ) -> AssignVerdict:
        connector, key, slug = choice
        say(
            get_logger("agentzaaheen.settings"), "assignment_decided", source=connector, verdict=verdict.value
        )
        shaped = _CONNECTOR.fullmatch(connector) is not None and _KEY.fullmatch(key) is not None
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action="settings.assignment",
                outcome=AuditOutcome.ALLOW if verdict is AssignVerdict.SAVED else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                target_ref=f"assignment:{connector}:{key}" if shaped else "assignment:unknown",
                details={"cleared": slug is None, "project": slug or ""},
            )
        )
        return verdict
