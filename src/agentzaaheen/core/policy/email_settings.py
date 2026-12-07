"""A workspace's email triage lists: who may read and change them, and how (ADR-045 E3, ADR-042 amendment a).

Three lists steer the escalation ladder (``core.sdk.email_triage``):

- **VIP senders**: their mail is L3 (only with DMARC pass);
- **routine categories**: the model may call an email in one of them L1
  (empty by default: nothing is L1);
- **languages handled**: an email in another language is L3 (English by default).

Who may do what follows the direction of risk (``policy.access``):

- reading them is a **member's** (``READ_EMAIL_SETTINGS``): VIP senders are
  addresses, so a viewer does not see them;
- a change that only **raises** classes (a VIP added, a routine category or a
  language removed) is an **admin's** (``RAISE_EMAIL_TRIAGE``);
- a change that **lowers** the ladder for some email (a routine category or a
  language added, a VIP removed) is an admin's **with their own passkey**
  (``LOWER_EMAIL_TRIAGE``), signing exactly the new lists of exactly this
  workspace: ``step:email-settings:{workspace}:{hash of the lists}``.

The lists are judged against the kept ones and saved only if those are still
the same (compare and swap), so a change judged "stricter" can never land on
lists someone changed meanwhile. Every save and every refusal is audited:
counts of addresses (never one address), category names, language codes and a
short hash of the new lists. Nothing here reads or sends an email.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.email_triage import (
    ListsChange,
    ListsProblem,
    TriageSettings,
    clean_lists,
    lists_change,
    lists_print,
    lists_problem,
)
from agentzaaheen.core.store import Database
from agentzaaheen.core.store.email_settings import EmailSettingsRows, TriageListsRow, settings_of

_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell two sets of lists apart, too little to learn one


class SettingsVerdict(StrEnum):
    """How a change of the lists ended (with :class:`ListsProblem` for lists that break a rule)."""

    SAVED = "email_settings.saved"
    UNCHANGED = "email_settings.unchanged"  # the same lists: nothing written, nothing audited
    NOT_ALLOWED = "email_settings.not_allowed"
    NEEDS_PASSKEY = "email_settings.needs_passkey"
    PASSKEY_FAILED = "email_settings.passkey_failed"
    CHANGED_MEANWHILE = "email_settings.changed_meanwhile"  # someone else saved first: look again


type ChangeVerdict = SettingsVerdict | ListsProblem


@dataclass(frozen=True)
class SettingsView:
    """What a person sees: the lists if they may read them, and whether they may change them."""

    may_read: bool
    may_change: bool
    lists: TriageSettings
    changed_at: datetime | None = None


def settings_purpose(workspace_id: UUID, lists: TriageSettings) -> str:
    """The challenge's purpose: this workspace and exactly these lists (a hash), and nothing else."""
    return f"step:email-settings:{workspace_id}:{lists_print(lists)[:32]}"


def _cleaned(wanted: TriageSettings) -> TriageSettings:
    return clean_lists(wanted.vip_senders, wanted.routine_categories, wanted.languages)


class EmailSettingsControl:
    """One tenant's workspace email triage lists: read, and change in the direction of risk."""

    def __init__(
        self, db: Database, tenant_id: UUID, *, passkeys: StepUp | None, clock: Callable[[], datetime]
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._passkeys = passkeys
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.email_settings")

    def _rows(self, workspace_id: UUID) -> EmailSettingsRows:
        return EmailSettingsRows(self._db.scoped(self._tenant, workspace_id))

    async def read(self, workspace_id: UUID, principal: Principal) -> SettingsView:
        """The lists for a member or above (the defaults until the first save); nothing for a viewer."""
        now = self._clock()
        if not authorize(
            principal.role, Operation.READ_EMAIL_SETTINGS, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed:
            return SettingsView(may_read=False, may_change=False, lists=TriageSettings())
        row = await self._rows(workspace_id).get()
        may_change = authorize(
            principal.role, Operation.RAISE_EMAIL_TRIAGE, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed
        changed_at = None if row is None else row.changed_at
        return SettingsView(
            may_read=True, may_change=may_change, lists=settings_of(row), changed_at=changed_at
        )

    async def options(self, workspace_id: UUID, wanted: TriageSettings) -> dict[str, object]:
        """Options for Windows Hello to sign exactly these lists here; refused if they break a rule."""
        lists = _cleaned(wanted)
        problem = lists_problem(lists)
        if problem is not None:
            raise PasskeyError(problem.value)
        if self._passkeys is None:
            return {}
        return await self._passkeys.step_up_options(settings_purpose(workspace_id, lists))

    async def change(
        self,
        workspace_id: UUID,
        wanted: TriageSettings,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> ChangeVerdict:
        """Keep ``wanted`` as this workspace's lists, if ``principal`` may make this change (see above)."""
        now = self._clock()
        lists = _cleaned(wanted)
        problem = lists_problem(lists)
        if problem is not None:
            return await self._decided(workspace_id, problem, lists, ListsChange(), principal, now)
        rows = self._rows(workspace_id)
        before = await rows.get()
        change = lists_change(settings_of(before), lists)
        if change.empty:
            return SettingsVerdict.UNCHANGED
        judged = await self._judged(workspace_id, lists, change, credential, principal, now)
        if judged is SettingsVerdict.NEEDS_PASSKEY:
            return judged  # a prompt for Windows Hello, not a decision: nothing is audited yet
        if isinstance(judged, SettingsVerdict):
            return await self._decided(workspace_id, judged, lists, change, principal, now)
        row = TriageListsRow(
            vip_senders=tuple(sorted(lists.vip_senders)),
            routine_categories=tuple(sorted(lists.routine_categories)),
            languages=tuple(sorted(lists.languages)),
            changed_by=principal.actor,
            changed_at=now,
            step_up_at=judged,
        )
        audit = self._ledger.chained(
            self._draft(workspace_id, SettingsVerdict.SAVED, lists, change, principal, now)
        )
        if not await rows.save(row, before=before, audit=audit):
            verdict = SettingsVerdict.CHANGED_MEANWHILE
            return await self._decided(workspace_id, verdict, lists, change, principal, now)
        self._said(SettingsVerdict.SAVED, change)
        return SettingsVerdict.SAVED

    async def _judged(  # noqa: PLR0913, PLR0917  # the change and who signs it
        self,
        workspace_id: UUID,
        lists: TriageSettings,
        change: ListsChange,
        credential: dict[str, object] | None,
        principal: Principal,
        now: datetime,
    ) -> SettingsVerdict | datetime | None:
        """Why ``principal`` may not make this change, or when their passkey signed it (``None``: no need)."""
        if not change.lowers:
            allowed = authorize(
                principal.role, Operation.RAISE_EMAIL_TRIAGE, Channel.DASHBOARD, step_up_at=None, now=now
            ).allowed
            return None if allowed else SettingsVerdict.NOT_ALLOWED
        # Would a fresh signature let this person lower it from the dashboard? If not, nothing is signed.
        if self._passkeys is None or not may_on_dashboard(principal.role, Operation.LOWER_EMAIL_TRIAGE, now):
            return SettingsVerdict.NOT_ALLOWED
        if credential is None:
            return SettingsVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(settings_purpose(workspace_id, lists), credential, by=principal)
        return SettingsVerdict.PASSKEY_FAILED if signed is None else signed

    def _said(self, verdict: ChangeVerdict, change: ListsChange) -> None:
        say(self._log, "email_settings_decided", verdict=verdict.value, changes=_changes(change),
            setting="lowers" if change.lowers else "raises")  # fmt: skip

    async def _decided(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        workspace_id: UUID,
        verdict: ChangeVerdict,
        lists: TriageSettings,
        change: ListsChange,
        principal: Principal,
        now: datetime,
    ) -> ChangeVerdict:
        """A refusal: logged and audited on its own (a save's entry goes in with the save)."""
        self._said(verdict, change)
        await self._ledger.record(self._draft(workspace_id, verdict, lists, change, principal, now))
        return verdict

    def _draft(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        workspace_id: UUID,
        verdict: ChangeVerdict,
        lists: TriageSettings,
        change: ListsChange,
        principal: Principal,
        now: datetime,
    ) -> AuditDraft:
        # Counts of addresses only; category names and language codes are our own fixed words. A list
        # that broke a rule is shown by its counts only (its values were not checked).
        checked = not isinstance(verdict, ListsProblem)
        return AuditDraft(
            at=now,
            actor=principal.actor,
            action="email_settings.change",
            outcome=AuditOutcome.ALLOW if verdict is SettingsVerdict.SAVED else AuditOutcome.DENY,
            reason_code=verdict.value,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref="settings:email-triage",
            details={
                "verdict": verdict.value,
                "lowers": change.lowers,
                "vip_count": len(lists.vip_senders),
                "vips_added": change.vips_added,
                "vips_removed": change.vips_removed,
                "routine": ",".join(sorted(lists.routine_categories)) if checked else None,
                "routine_added": ",".join(change.routine_added),
                "routine_removed": ",".join(change.routine_removed),
                "languages": ",".join(sorted(lists.languages)) if checked else None,
                "languages_added": ",".join(change.languages_added),
                "languages_removed": ",".join(change.languages_removed),
                "lists_print": lists_print(lists)[:_HASH_CHARS] if checked else None,
            },
        )


def _changes(change: ListsChange) -> int:
    """How many values a change moves (addresses counted, never named)."""
    return (
        change.vips_added
        + change.vips_removed
        + len(change.routine_added)
        + len(change.routine_removed)
        + len(change.languages_added)
        + len(change.languages_removed)
    )


__all__ = [
    "ChangeVerdict",
    "EmailSettingsControl",
    "SettingsVerdict",
    "SettingsView",
    "settings_purpose",
]
