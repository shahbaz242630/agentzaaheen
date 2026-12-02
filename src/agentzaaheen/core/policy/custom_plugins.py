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
- **Nothing is usable.** There is no approval here: the plugin's skills, MCP
  servers, hooks and scripts reach no agent and no chat. Approving skills and
  adding its web MCP servers as requests come with slice 4b.
- **Removing** works at once (it only takes away), and the row stays as a
  record of what was uploaded.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.policy.access import Channel, Operation, Role, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import RESERVED_NAMES
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.registry import ItemError, PluginUpload, read_upload
from agentzaaheen.core.registry.bundles import MAX_NAME, PLUGIN_NAME
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import CustomPluginRow, CustomPluginRows, Database, NewPlugin

_ACTORS: Mapping[Role, str] = {
    Role.CHAIRMAN: "user:chairman",
    Role.VIEWER: "user:viewer",
    Role.AI_OPERATOR: "operator:claude",
    Role.AGENT_AUDITOR: "system:agent-auditor",
}


class PluginVerdict(StrEnum):
    """What happened to one attempt. Safe to log, audit and show."""

    DONE = "plugin.done"
    NOT_ALLOWED = "plugin.not_allowed"
    REFUSED = "plugin.refused"  # the zip broke a rule; ``why`` says which, in plain words
    RESERVED_NAME = "plugin.reserved_name"
    NAME_TAKEN = "plugin.name_taken"  # a live plugin has that name, or the list is full
    UNKNOWN_PLUGIN = "plugin.unknown_plugin"


class Refusal:
    """Why an upload was refused: a reason code and a plain sentence.

    The sentence is ours, but it may quote a path or field name from the zip
    (checked: no control characters or invisible marks); the page shows it as plain text.
    """

    def __init__(self, code: str, why: str) -> None:
        self.code = code
        self.why = why


class CustomPluginControl:
    """One tenant's uploaded plugins: list, review, upload, remove."""

    def __init__(self, db: Database, tenant_id: UUID, *, taken: Iterable[str]) -> None:
        self._rows = CustomPluginRows(db.scoped(tenant_id))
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
        self, data: bytes, *, role: Role, channel: Channel, now: datetime
    ) -> tuple[PluginVerdict, Refusal | None]:
        """Keep the plugin in ``data`` for review (nothing in it runs). With REFUSED, also why."""
        refusal: Refusal | None = None
        name: str | None = None
        verdict = self._judge(Operation.UPLOAD_CUSTOM_PLUGIN, role, channel, now)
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
                    added = await self._rows.add(plugin, added_by=_ACTORS[role], added_at=now)
                    verdict = PluginVerdict.DONE if added else PluginVerdict.NAME_TAKEN
        await self._audit("custom_plugin.upload", verdict, _ACTORS[role], now=now, name=name,
                          code=refusal.code if refusal else None, size=len(data))  # fmt: skip
        return verdict, refusal

    async def remove(self, name: str, *, role: Role, channel: Channel, now: datetime) -> PluginVerdict:
        """Remove an uploaded plugin (its row is kept as a record)."""
        verdict = self._judge(Operation.REMOVE_CUSTOM_PLUGIN, role, channel, now)
        if verdict is None:
            removed = _usable(name) and await self._rows.remove(name, by=_ACTORS[role], at=now)
            verdict = PluginVerdict.DONE if removed else PluginVerdict.UNKNOWN_PLUGIN
        await self._audit("custom_plugin.remove", verdict, _ACTORS[role], now=now, name=name)
        return verdict

    @staticmethod
    def _judge(operation: Operation, role: Role, channel: Channel, now: datetime) -> PluginVerdict | None:
        if not authorize(role, operation, channel, step_up_at=None, now=now).allowed:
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
    ) -> None:
        shown = name if name is not None and _usable(name) else "(not a usable name)"
        say(self._log, "custom_plugin_decided", action=action, actor=actor, plugin=shown,
            verdict=verdict.value, code=code, bytes=size)  # fmt: skip
        details: dict[str, str | int | bool | None] = {"verdict": verdict.value}
        if code is not None:
            details["code"] = code
        if size is not None:
            details["bytes"] = size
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
