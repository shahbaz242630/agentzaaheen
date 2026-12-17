"""Custom plugins: upload one for review, look at it, remove it (ADR-041 slice 4a).

Every attempt is judged by :func:`authorize` (who, from where), then by the
rules below, and written to the audit log, refusals included.

- **Uploading** reads the zip in memory (``registry.read_upload``): nothing in
  it is written to disk, run, imported or installed. A zip that breaks any
  rule (paths, links, sizes, secrets) is refused whole, with a plain reason.
- **The name** is the plugin's own (from its manifest) and may not be one of
  ours: not a reserved word, not a plugin already on this laptop, so an
  uploaded plugin never poses as something Agent Zaaheen has.
- **What is kept** is the review: every file's path, size, SHA-256 and kind,
  the text of its text files (hidden marks made visible), its skills, its MCP
  servers, its hooks and scripts. Kept as uploaded; never changed.
- **Approving (slice 4b)** makes only the skills the Chairman ticked usable,
  and only by the chat, as untrusted text: Windows Hello signs that plugin's
  fingerprint with exactly those skills (each by id and fingerprint), so the
  signature approves nothing else. Only skills the review found usable, whose
  ``SKILL.md`` text was kept, can be ticked. An upload never changes, so an
  approval cannot drift. Hooks, scripts, commands and agents are never usable;
  its MCP servers go through the MCP tab like any other.
- **Switching off** works at once, without a passkey.
- **Removing** works at once (it only takes away), and the row stays as a
  record of what was uploaded.
"""

from __future__ import annotations

import hashlib
import posixpath
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import RESERVED_NAMES
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.registry import Invocation, ItemError, PluginUpload, read_upload
from agentzaaheen.core.registry.bundles import MAX_NAME, PLUGIN_NAME
from agentzaaheen.core.registry.files import split_frontmatter
from agentzaaheen.core.registry.skills import SKILL_FILE, parse_skill
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import CustomPluginRow, CustomPluginRows, Database, NewPlugin

_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell apart


class PluginVerdict(StrEnum):
    """What happened to one attempt. Safe to log, audit and show."""

    DONE = "plugin.done"
    NOT_ALLOWED = "plugin.not_allowed"
    REFUSED = "plugin.refused"  # the zip broke a rule; ``why`` says which, in plain words
    RESERVED_NAME = "plugin.reserved_name"
    NAME_TAKEN = "plugin.name_taken"  # a live plugin has that name, or the list is full
    UNKNOWN_PLUGIN = "plugin.unknown_plugin"
    # Slice 4b.
    NEEDS_PASSKEY = "plugin.needs_passkey"  # sign this exact approval with Windows Hello, then send it again
    PASSKEY_FAILED = "plugin.passkey_failed"
    CHANGED = "plugin.changed"  # the plugin shown is not the one kept (another upload under that name)
    NO_SKILLS = "plugin.no_skills"  # approving needs at least one ticked skill
    UNKNOWN_SKILL = "plugin.unknown_skill"  # a ticked skill is not a usable skill of this upload
    ALREADY_APPROVED = "plugin.already_approved"
    NOT_ON = "plugin.not_on"  # switching off a plugin that is not approved


class Refusal:
    """Why an upload was refused: a reason code and a plain sentence.

    The sentence is ours, but it may quote a path or field name from the zip
    (checked: no control characters or invisible marks); the page shows it as plain text.
    """

    def __init__(self, code: str, why: str) -> None:
        self.code = code
        self.why = why


@dataclass(frozen=True)
class PluginSkill:
    """An approved skill as the chat gets it: the plugin, the skill, and its instructions (untrusted).

    ``triggers`` are the phrases its reviewed SKILL.md declares (the chat may open it by them).
    """

    plugin: str
    id: str
    description: str
    invocation: Invocation
    instructions: str
    triggers: tuple[str, ...] = ()

    @property
    def choice(self) -> str:
        """How the chat names it: ``<plugin>/<skill>`` (never one of our own skill ids)."""
        return f"{self.plugin}/{self.id}"


class StepUp(Protocol):
    """Windows Hello signing one exact change (``PasskeyApprovals`` in real use)."""

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        """Options to sign exactly ``purpose``."""
        ...

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        """When ``by``'s good signature (their own passkey) for exactly ``purpose`` was checked, or None."""
        ...


def approve_purpose(plugin_id: UUID, fingerprint: str, skills: Iterable[tuple[str, str]]) -> str:
    """The challenge's purpose for approving one upload with exactly these skills."""
    picked = "\n".join(f"{skill_id}:{print_}" for skill_id, print_ in sorted(set(skills)))
    short = hashlib.sha256(picked.encode("utf-8")).hexdigest()[:_HASH_CHARS]
    return f"step:plugin-approve:{plugin_id}:{fingerprint[:_HASH_CHARS]}:{short}"


class CustomPluginControl:
    """One tenant's uploaded plugins: list, review, upload, approve, switch off, remove."""

    def __init__(
        self, db: Database, tenant_id: UUID, *, taken: Iterable[str], passkeys: StepUp | None = None
    ) -> None:
        self._rows = CustomPluginRows(db.scoped(tenant_id))
        self._passkeys = passkeys
        self._ledger = Ledger(db, tenant_id)
        self._reserved = RESERVED_NAMES | frozenset(taken)
        self._log = get_logger("agentzaaheen.custom_plugins")

    async def plugins(self) -> list[CustomPluginRow]:
        """Every plugin uploaded and not removed (without the files' text)."""
        return await self._rows.live()

    async def review(self, name: str) -> PluginUpload | None:
        """Everything kept about one live plugin, for the review screen; None if there is none."""
        if not _usable(name):
            return None
        row = await self._rows.get(name)
        return None if row is None else PluginUpload.model_validate(row.review)

    async def upload(  # the zip, then who sent it from where
        self, data: bytes, *, principal: Principal, channel: Channel, now: datetime
    ) -> tuple[PluginVerdict, Refusal | None]:
        """Keep the plugin in ``data`` for review (nothing in it runs). With REFUSED, also why."""
        refusal: Refusal | None = None
        name: str | None = None
        verdict = self._judge(Operation.UPLOAD_CUSTOM_PLUGIN, principal, channel, now)
        if verdict is None:
            try:
                found = read_upload(data)
            except ItemError as exc:
                verdict, refusal = PluginVerdict.REFUSED, Refusal(exc.code, exc.message)
            else:
                name = found.name
                if name in self._reserved:
                    verdict = PluginVerdict.RESERVED_NAME
                else:
                    plugin = NewPlugin(
                        id=uuid4(),
                        name=name,
                        layout=found.layout.value,
                        fingerprint=found.fingerprint,
                        size=found.size,
                        review=found.model_dump(mode="json"),
                    )
                    added = await self._rows.add(plugin, added_by=principal.actor, added_at=now)
                    verdict = PluginVerdict.DONE if added else PluginVerdict.NAME_TAKEN
        await self._audit("custom_plugin.upload", verdict, principal.actor, now=now, name=name,
                          code=refusal.code if refusal else None, size=len(data))  # fmt: skip
        return verdict, refusal

    async def approve_options(self, name: str, fingerprint: str, skills: Sequence[str]) -> dict[str, object]:
        """Options for Windows Hello to sign approving exactly these skills of this upload."""
        row, picked, verdict = await self._approvable(name, fingerprint, skills)
        if row is None or self._passkeys is None:
            raise PasskeyError((verdict or PluginVerdict.NOT_ALLOWED).value)
        return await self._passkeys.step_up_options(approve_purpose(row.id, fingerprint, picked))

    async def approve(  # noqa: PLR0913  # the plugin, what was seen and ticked, the signature, who, when
        self,
        name: str,
        fingerprint: str,
        skills: Sequence[str],
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        now: datetime,
    ) -> PluginVerdict:
        """Approve the ticked skills of this upload, once ``principal`` signed exactly that."""
        row, picked, verdict = await self._approvable(name, fingerprint, skills)
        if row is not None and self._passkeys is not None:
            verdict = self._signed(principal, now)
            if verdict is None:
                if credential is None:
                    return PluginVerdict.NEEDS_PASSKEY
                purpose = approve_purpose(row.id, fingerprint, picked)
                verdict = self._signed(
                    principal, await self._passkeys.step_up(purpose, credential, by=principal)
                )
            if verdict is None:
                done = await self._rows.approve(
                    row.id, fingerprint=fingerprint, skills=picked, by=principal.actor, at=now
                )
                verdict = PluginVerdict.DONE if done else PluginVerdict.CHANGED  # changed under us
        verdict = verdict or PluginVerdict.NOT_ALLOWED
        await self._audit(
            "custom_plugin.approve",
            verdict,
            principal.actor,
            now=now,
            name=name,
            skills=len(set(skills)),
        )
        return verdict

    async def switch_off(
        self, name: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> PluginVerdict:
        """Back to waiting for review at once: the approval is cleared (no passkey: it only takes away)."""
        verdict = self._judge(Operation.SWITCH_OFF_CUSTOM_PLUGIN, principal, channel, now)
        if verdict is None:
            if not _usable(name) or await self._rows.get(name) is None:
                verdict = PluginVerdict.UNKNOWN_PLUGIN
            else:
                verdict = PluginVerdict.DONE if await self._rows.switch_off(name) else PluginVerdict.NOT_ON
        await self._audit("custom_plugin.switch_off", verdict, principal.actor, now=now, name=name)
        return verdict

    async def skills_on(self) -> list[PluginSkill]:
        """Every approved skill of every approved plugin, with its instructions, for the chat."""
        found: list[PluginSkill] = []
        for row in await self._rows.approved():
            if row.approval is None:  # pragma: no cover  # the database keeps approved rows whole
                continue
            review = PluginUpload.model_validate(row.review)
            approved = set(row.approval.skills)
            for skill in review.skills:
                if skill.id is None or (skill.id, skill.fingerprint) not in approved:
                    continue
                usable = _usable_skill(review, skill.id)
                if usable is not None:
                    found.append(usable)
        return found

    async def _approvable(  # noqa: PLR0911  # one return per reason, read top to bottom
        self, name: str, fingerprint: str, skills: Sequence[str]
    ) -> tuple[CustomPluginRow | None, tuple[tuple[str, str], ...], PluginVerdict | None]:
        """The plugin, and the ticked skills (id, fingerprint), that may be approved; or why not."""
        nothing: tuple[tuple[str, str], ...] = ()
        if self._passkeys is None:
            return None, nothing, PluginVerdict.NOT_ALLOWED
        row = await self._rows.get(name) if _usable(name) else None
        if row is None:
            return None, nothing, PluginVerdict.UNKNOWN_PLUGIN
        if row.status == "approved":
            return None, nothing, PluginVerdict.ALREADY_APPROVED
        if row.fingerprint != fingerprint:
            return None, nothing, PluginVerdict.CHANGED
        if not skills:
            return None, nothing, PluginVerdict.NO_SKILLS
        review = PluginUpload.model_validate(row.review)
        picked: list[tuple[str, str]] = []
        for skill_id in sorted(set(skills)):
            usable = _usable_skill(review, skill_id)
            found = next((s for s in review.skills if s.id == skill_id), None)
            if usable is None or found is None or found.fingerprint is None:
                return None, nothing, PluginVerdict.UNKNOWN_SKILL
            picked.append((skill_id, found.fingerprint))
        return row, tuple(picked), None

    @staticmethod
    def _signed(principal: Principal, signed: datetime | None) -> PluginVerdict | None:
        """Judged when ``principal``'s signature was checked (or would be); no signature, no change."""
        if signed is None:
            return PluginVerdict.PASSKEY_FAILED
        decision = authorize(
            principal.role, Operation.APPROVE_CUSTOM_PLUGIN, Channel.DASHBOARD, step_up_at=signed, now=signed
        )
        return None if decision.allowed else PluginVerdict.NOT_ALLOWED

    async def remove(
        self, name: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> PluginVerdict:
        """Remove an uploaded plugin (its row is kept as a record)."""
        verdict = self._judge(Operation.REMOVE_CUSTOM_PLUGIN, principal, channel, now)
        if verdict is None:
            removed = _usable(name) and await self._rows.remove(name, by=principal.actor, at=now)
            verdict = PluginVerdict.DONE if removed else PluginVerdict.UNKNOWN_PLUGIN
        await self._audit("custom_plugin.remove", verdict, principal.actor, now=now, name=name)
        return verdict

    @staticmethod
    def _judge(
        operation: Operation, principal: Principal, channel: Channel, now: datetime
    ) -> PluginVerdict | None:
        if not authorize(principal.role, operation, channel, step_up_at=None, now=now).allowed:
            return PluginVerdict.NOT_ALLOWED
        return None

    async def _audit(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        verdict: PluginVerdict,
        actor: str,
        *,
        now: datetime,
        name: str | None,
        code: str | None = None,
        size: int | None = None,
        skills: int | None = None,
    ) -> None:
        shown = name if name is not None and _usable(name) else "(not a usable name)"
        say(self._log, "custom_plugin_decided", action=action, actor=actor, plugin=shown,
            verdict=verdict.value, code=code, bytes=size)  # fmt: skip
        details: dict[str, str | int | bool | None] = {"verdict": verdict.value}
        if code is not None:
            details["code"] = code
        if size is not None:
            details["bytes"] = size
        if skills is not None:
            details["skills"] = skills
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=actor,
                action=action,
                outcome=AuditOutcome.ALLOW if verdict is PluginVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                target_ref=f"custom_plugin:{shown}",
                details=details,
            )
        )


def _usable(name: str) -> bool:
    return len(name) <= MAX_NAME and PLUGIN_NAME.match(name) is not None


def _usable_skill(review: PluginUpload, skill_id: str) -> PluginSkill | None:
    """The skill ``skill_id`` of this upload as the chat would get it; None if it is not usable."""
    skill = next((s for s in review.skills if s.id == skill_id), None)
    if skill is None or skill.problem is not None or skill.description is None or skill.invocation is None:
        return None
    text = next((f.text for f in review.files if f.path == f"{skill.folder}/{SKILL_FILE}"), None)
    if text is None:  # not kept (too long to show): never approved unread
        return None
    try:
        _, body = split_frontmatter(text, SKILL_FILE)
    except ItemError:  # pragma: no cover  # the review only marks a skill usable once its header split
        return None
    return PluginSkill(
        plugin=review.name,
        id=skill_id,
        description=skill.description,
        invocation=skill.invocation,
        instructions=body.strip(),
        triggers=_triggers(text, skill.folder, skill.fingerprint),
    )


def _triggers(text: str, folder: str, files_print: str | None) -> tuple[str, ...]:
    """The trigger phrases the reviewed ``SKILL.md`` declares; none if they cannot be read.

    Read from the kept text itself, so a review kept before triggers existed gets them too, and a
    phrase list the rules now refuse only means the chat never opens the skill by itself.
    """
    if files_print is None:  # pragma: no cover  # a usable skill always has its fingerprint
        return ()
    try:
        return parse_skill(text, posixpath.basename(folder), files_print).triggers
    except ItemError:
        return ()
