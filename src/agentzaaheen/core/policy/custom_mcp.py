"""Custom MCP servers: add, test, save a key, approve, switch off, remove (ADR-041 slices 1 and 2).

Every attempt is judged by :func:`authorize` (who, from where, and for the two
risky changes a fresh passkey), then by the rules below, and written to the
audit log, refusals included.

- **Names** are lowercase letters, digits, ``-`` or ``_``, start with a
  letter, at most 32 characters, and may not be one of ours (a registry
  item's id or a reserved word), so a custom server can never pose as
  something Agent Zaaheen already has.
- **Addresses** are checked by the network layer's rule (public https only,
  no user, password, query or fragment) before anything is kept.
- **A test** only lists tools; what it found replaces the last test. It sends
  the server's own key, if one is saved, and nothing else of ours.
- **The key** is typed once and sealed in the vault, in a slot named after
  the server's row id (:func:`key_connector`), so a server added later under
  the same name never gets an old key. Saving needs Windows Hello to sign that
  exact key for that exact server. Removing a server deletes its key.
- **Approving** needs a test that listed tools; the page sends the
  fingerprint of the list the Chairman saw and the tools he ticked "only
  reads" (every other tool stays an acting tool: a server's own hints are
  never trusted). Windows Hello signs that server, that list and those ticks,
  so the signature approves nothing else; a list that changed since the page
  was shown is refused.
- **Drift:** :meth:`CustomMcpControl.check_drift` re-tests every approved
  server (at start and hourly); one that lists other tools turns ``changed``
  and is off until approved again. One that cannot be reached stays approved.
- **Switching off** works at once, without a passkey.

Nothing here gives a server to an agent or the chat (slice 3). The policy
layer never talks to the network or the vault itself: the address check, the
test, the key slots and the passkey are handed in.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.claude_key import KeySlot
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.store import (
    AllSealedSecrets,
    CustomMcpRow,
    CustomMcpRows,
    Database,
    McpTest,
    McpToolRow,
    StoreError,
)

NAME_RULE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# Words of ours a custom server may never take, besides every registry item's id.
RESERVED_NAMES = frozenset(
    {
        "admin", "agent", "agents", "agentzaaheen", "anthropic", "board", "broker", "browser", "chat",
        "claude", "cloudflare", "computer", "dashboard", "files", "github", "grafana", "healthchecks", "mcp",
        "ntfy", "paddle", "policy", "registry", "runner", "shell", "supabase", "system", "uptime", "vault",
        "zaaheen",
    }
)  # fmt: skip
DRIFT_CHECK = "system:mcp-drift-check"
# What a failed test says, from the network layer's reason code.
_OUTCOMES: Mapping[str, str] = {
    "net.blocked": "mcp.blocked",
    "net.auth": "mcp.needs_key",
    "net.timeout": "mcp.no_answer",
    "net.unavailable": "mcp.no_answer",
    "net.rate_limited": "mcp.busy",
    "net.server_error": "mcp.server_error",
    "net.client_error": "mcp.refused",
    "net.too_large": "mcp.too_big",
    "net.bad_response": "mcp.not_mcp",
}
LISTED = "mcp.listed"
FAILED = "mcp.failed"  # any failure the network layer did not name
KEY_UNOPENED = "mcp.key_unopened"  # a key is saved but the vault would not open it: not tested without it
KEY_NAME = "api_key"
MIN_KEY_CHARS = 8
MAX_KEY_CHARS = 4096
_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell apart, far too little to learn anything


class McpVerdict(StrEnum):
    """What happened to one attempt. Safe to log, audit and show."""

    DONE = "mcp.done"
    NOT_ALLOWED = "mcp.not_allowed"
    BAD_NAME = "mcp.bad_name"
    RESERVED_NAME = "mcp.reserved_name"
    BAD_ADDRESS = "mcp.bad_address"
    NAME_TAKEN = "mcp.name_taken"  # a live server has that name, or the list is full
    UNKNOWN_SERVER = "mcp.unknown_server"
    # Slice 2.
    NEEDS_PASSKEY = "mcp.needs_passkey"  # sign this exact change with Windows Hello, then send it again
    PASSKEY_FAILED = "mcp.passkey_failed"
    NO_VAULT = "mcp.no_vault"  # the vault's master key file was not found at start
    BAD_KEY = "mcp.bad_key"
    NOT_LISTED = "mcp.not_listed"  # approving needs a test that listed its tools
    LIST_CHANGED = "mcp.list_changed"  # the tools listed now are not the ones shown when approving
    UNKNOWN_TOOL = "mcp.unknown_tool"  # an "only reads" tick names no listed tool
    ALREADY_APPROVED = "mcp.already_approved"
    NOT_ON = "mcp.not_on"  # switching off a server that is not approved or changed


class ToolSeen(Protocol):
    """One tool a test listed."""

    @property
    def name(self) -> str:
        """The tool's name."""
        ...

    @property
    def description(self) -> str:
        """What the server says the tool does (untrusted)."""
        ...


class Listing(Protocol):
    """What a test found (``net.McpListing``)."""

    @property
    def server_name(self) -> str:
        """The name the server gave itself (untrusted)."""
        ...

    @property
    def tools(self) -> Sequence[ToolSeen]:
        """Every usable tool listed."""
        ...

    @property
    def skipped(self) -> int:
        """Tools left out because their name was not usable."""
        ...

    @property
    def fingerprint(self) -> str:
        """SHA-256 over every tool's name, description and input shape."""
        ...


class McpKeySlot(KeySlot, Protocol):
    """One server's sealed key slot (the broker's ``SealedSlot`` in real use)."""

    async def forget(self) -> bool:
        """Delete the sealed key; False if there was none."""
        ...


class StepUp(Protocol):
    """Windows Hello signing one exact change (``PasskeyApprovals`` in real use)."""

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        """Options to sign exactly ``purpose``."""
        ...

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        """When ``by``'s good signature (their own passkey) for exactly ``purpose`` was checked, or None."""
        ...


AddressCheck = Callable[[str], str]  # the cleaned address, or raises SourceError
Tester = Callable[[str, SecretStr | None], Awaitable[Listing]]  # the address and the server's key, if any
KeySlots = Callable[[UUID], McpKeySlot]  # one server's slot, from its row id


def key_connector(server_id: UUID) -> str:
    """The vault slot's connector for one server: its row id, never its name."""
    return f"mcp-{server_id.hex}"


def key_problem(raw: str) -> str | None:
    """Why ``raw`` cannot be a server's key, in a few words; ``None`` if it may be one."""
    if len(raw) < MIN_KEY_CHARS:
        return "it is too short"
    if len(raw) > MAX_KEY_CHARS:
        return "it is too long"
    if not raw.isascii() or not raw.isprintable() or " " in raw:
        return "it contains spaces or control characters"
    return None


def _short(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_HASH_CHARS]


def key_purpose(server_id: UUID, key: SecretStr) -> str:
    """The challenge's purpose for saving ``key`` for one server: its signature fits nothing else."""
    return f"step:mcp-key:{server_id}:{_short(key.get_secret_value())}"


def approve_purpose(server_id: UUID, fingerprint: str, read_only: Iterable[str]) -> str:
    """The challenge's purpose for approving one server's exact tool list with exactly these ticks."""
    ticks = _short("\n".join(sorted(set(read_only))))
    return f"step:mcp-approve:{server_id}:{fingerprint[:_HASH_CHARS]}:{ticks}"


class CustomMcpControl:
    """One tenant's custom MCP servers: list, add, test, key, approve, switch off, remove."""

    def __init__(  # noqa: PLR0913  # the store, what is taken, the network steps, the vault, the passkey
        self,
        db: Database,
        tenant_id: UUID,
        *,
        taken: Iterable[str],
        check_address: AddressCheck,
        tester: Tester,
        keys: KeySlots | None = None,
        key_workspace: UUID | None = None,
        passkeys: StepUp | None = None,
    ) -> None:
        self._rows = CustomMcpRows(db.scoped(tenant_id))
        self._secrets = AllSealedSecrets(db.scoped(tenant_id))
        self._ledger = Ledger(db, tenant_id)
        self._reserved = RESERVED_NAMES | frozenset(taken)
        self._check_address = check_address
        self._tester = tester
        self._keys = keys
        self._key_workspace = key_workspace
        self._passkeys = passkeys
        self._log = get_logger("agentzaaheen.custom_mcp")

    async def servers(self) -> list[CustomMcpRow]:
        """Every server added and not removed, with its last test and approval."""
        return await self._rows.live()

    async def keys_saved(self) -> dict[UUID, datetime]:
        """When each server's key was saved, by server id (never the key)."""
        if self._key_workspace is None:
            return {}
        # Each live server's own slot, by its exact name: nothing else can be read as one of them.
        slots = {key_connector(server.id): server.id for server in await self._rows.live()}
        return {
            slots[cred.slot.connector]: cred.updated_at
            for cred in await self._secrets.dates()
            if cred.slot.project_id == self._key_workspace
            and cred.slot.name == KEY_NAME
            and cred.slot.connector in slots
        }

    async def add(  # the server, then who asked from where
        self, name: str, url: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> tuple[McpVerdict, str | None]:
        """Add a server as a request (nothing calls it). With BAD_ADDRESS, also why, in plain words."""
        why: str | None = None
        address = ""
        verdict = self._judge(Operation.ADD_CUSTOM_MCP, principal, channel, now) or self._name_problem(name)
        if verdict is None:
            try:
                address = self._check_address(url)
            except SourceError as exc:
                verdict, why = McpVerdict.BAD_ADDRESS, getattr(exc, "plain", None)
        if verdict is None:
            added = await self._rows.add(uuid4(), name, address, added_by=principal.actor, added_at=now)
            verdict = McpVerdict.DONE if added else McpVerdict.NAME_TAKEN
        await self._audit("custom_mcp.add", verdict, principal.actor, now=now, name=name)
        return verdict, why

    async def test(self, name: str, *, principal: Principal, channel: Channel, now: datetime) -> McpVerdict:
        """List the server's tools and keep what was found. DONE means the test ran, whatever it found."""
        outcome: str | None = None
        verdict = self._judge(Operation.TEST_CUSTOM_MCP, principal, channel, now)
        if verdict is None:
            server = await self._rows.get(name)
            if server is None:
                verdict = McpVerdict.UNKNOWN_SERVER
            else:
                outcome, status = await self._tested(server, now, principal.actor)
                verdict = McpVerdict.DONE if status is not None else McpVerdict.UNKNOWN_SERVER
        await self._audit("custom_mcp.test", verdict, principal.actor, now=now, name=name, outcome=outcome)
        return verdict

    async def check_drift(self, now: datetime) -> int:
        """Re-test every approved server; how many turned ``changed`` (off until approved again)."""
        changed = 0
        for server in await self._rows.live():
            if server.status != "approved":
                continue
            _, status = await self._tested(server, now, DRIFT_CHECK)
            changed += status == "changed"
        say(self._log, "custom_mcp_drift_checked", entries=changed)
        return changed

    async def key_options(self, name: str, key: SecretStr) -> dict[str, object]:
        """Options for Windows Hello to sign saving exactly ``key`` for ``name``, if it may be saved."""
        server, verdict = await self._for_key(name, key)
        if server is None or self._passkeys is None:
            raise PasskeyError((verdict or McpVerdict.NO_VAULT).value)
        return await self._passkeys.step_up_options(key_purpose(server.id, key))

    async def save_key(  # the server, the key, the signature, then who and when
        self,
        name: str,
        key: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        now: datetime,
    ) -> McpVerdict:
        """Seal ``key`` for ``name`` once ``principal`` signed this exact save; audited (never the key)."""
        server, verdict = await self._for_key(name, key)
        if server is not None and self._passkeys is not None and self._keys is not None:
            verdict = self._judge(
                Operation.SAVE_CUSTOM_MCP_KEY, principal, Channel.DASHBOARD, now, step_up_at=now
            )
            if verdict is None:
                if credential is None:
                    return McpVerdict.NEEDS_PASSKEY
                signed = await self._passkeys.step_up(key_purpose(server.id, key), credential, by=principal)
                verdict = self._signed(Operation.SAVE_CUSTOM_MCP_KEY, principal, signed)
            if verdict is None:
                await self._keys(server.id).save(key)
                verdict = McpVerdict.DONE
        await self._audit("custom_mcp.save_key", verdict or McpVerdict.NO_VAULT, principal.actor,
                          now=now, name=name)  # fmt: skip
        return verdict or McpVerdict.NO_VAULT

    async def approve_options(
        self, name: str, fingerprint: str, read_only: Sequence[str]
    ) -> dict[str, object]:
        """Options for Windows Hello to sign approving exactly this list with these ticks."""
        server, verdict = await self._approvable(name, fingerprint, read_only)
        if server is None or self._passkeys is None:
            raise PasskeyError((verdict or McpVerdict.NOT_ALLOWED).value)
        return await self._passkeys.step_up_options(approve_purpose(server.id, fingerprint, read_only))

    async def approve(  # noqa: PLR0913  # the server, what was seen and ticked, the signature, who, when
        self,
        name: str,
        fingerprint: str,
        read_only: Sequence[str],
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        now: datetime,
    ) -> McpVerdict:
        """Approve its listed tools, ``read_only`` ticked "only reads", once ``principal`` signed it."""
        server, verdict = await self._approvable(name, fingerprint, read_only)
        if server is not None and self._passkeys is not None:
            verdict = self._judge(
                Operation.APPROVE_CUSTOM_MCP, principal, Channel.DASHBOARD, now, step_up_at=now
            )
            if verdict is None:
                if credential is None:
                    return McpVerdict.NEEDS_PASSKEY
                purpose = approve_purpose(server.id, fingerprint, read_only)
                signed = await self._passkeys.step_up(purpose, credential, by=principal)
                verdict = self._signed(Operation.APPROVE_CUSTOM_MCP, principal, signed)
            if verdict is None:
                ticks = tuple(sorted(set(read_only)))
                done = await self._rows.approve(
                    server.id, fingerprint=fingerprint, read_only=ticks, by=principal.actor, at=now
                )
                verdict = McpVerdict.DONE if done else McpVerdict.LIST_CHANGED  # changed under us
        verdict = verdict or McpVerdict.NOT_ALLOWED
        tools = (
            0
            if server is None or server.test is None or server.test.tools is None
            else len(server.test.tools)
        )
        await self._audit("custom_mcp.approve", verdict, principal.actor, now=now, name=name,
                          extra={"tools": tools, "read_only": len(set(read_only))})  # fmt: skip
        return verdict

    async def switch_off(
        self, name: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> McpVerdict:
        """Back to a request at once: the approval is cleared (no passkey: it only takes power away)."""
        verdict = self._judge(Operation.SWITCH_OFF_CUSTOM_MCP, principal, channel, now)
        if verdict is None:
            if await self._rows.get(name) is None:
                verdict = McpVerdict.UNKNOWN_SERVER
            else:
                verdict = McpVerdict.DONE if await self._rows.switch_off(name) else McpVerdict.NOT_ON
        await self._audit("custom_mcp.switch_off", verdict, principal.actor, now=now, name=name)
        return verdict

    async def remove(self, name: str, *, principal: Principal, channel: Channel, now: datetime) -> McpVerdict:
        """Remove a server (its row is kept as a record) and delete its key."""
        verdict = self._judge(Operation.REMOVE_CUSTOM_MCP, principal, channel, now)
        if verdict is None:
            server = await self._rows.get(name)
            removed = server is not None and await self._rows.remove(name, by=principal.actor, at=now)
            verdict = McpVerdict.DONE if removed else McpVerdict.UNKNOWN_SERVER
            if removed and server is not None and self._keys is not None:
                try:
                    await self._keys(server.id).forget()
                except StoreError as exc:  # unusable anyway: the slot is named after a removed row
                    say(self._log, "custom_mcp_key_not_deleted", server=name, code=exc.code.value)
        await self._audit("custom_mcp.remove", verdict, principal.actor, now=now, name=name)
        return verdict

    async def _for_key(self, name: str, key: SecretStr) -> tuple[CustomMcpRow | None, McpVerdict | None]:
        """The server a key may be saved for, or why not."""
        if self._keys is None or self._passkeys is None:
            return None, McpVerdict.NO_VAULT
        if key_problem(key.get_secret_value()) is not None:
            return None, McpVerdict.BAD_KEY
        server = await self._rows.get(name)
        if server is None:
            return None, McpVerdict.UNKNOWN_SERVER
        if not self._keys(server.id).ready:
            return None, McpVerdict.NO_VAULT
        return server, None

    async def _approvable(  # noqa: PLR0911  # one return per reason, read top to bottom
        self, name: str, fingerprint: str, read_only: Sequence[str]
    ) -> tuple[CustomMcpRow | None, McpVerdict | None]:
        """The server that may be approved with this list and these ticks, or why not."""
        if self._passkeys is None:
            return None, McpVerdict.NOT_ALLOWED
        server = await self._rows.get(name)
        if server is None:
            return None, McpVerdict.UNKNOWN_SERVER
        if server.status == "approved":
            return None, McpVerdict.ALREADY_APPROVED
        test = server.test
        if test is None or test.tools is None or test.fingerprint is None:
            return None, McpVerdict.NOT_LISTED
        if test.fingerprint != fingerprint:
            return None, McpVerdict.LIST_CHANGED
        listed = {tool.name for tool in test.tools}
        if any(tick not in listed for tick in read_only):
            return None, McpVerdict.UNKNOWN_TOOL
        return server, None

    async def _tested(self, server: CustomMcpRow, now: datetime, actor: str) -> tuple[str, str | None]:
        """Test one server with its key, keep the result; (the outcome, its status after, or None)."""
        found = await self._run(server, now)
        status = await self._rows.record_test(server.id, found)
        if status == "changed" and server.status == "approved":
            say(self._log, "custom_mcp_changed", server=server.name)
            await self._audit("custom_mcp.changed", McpVerdict.DONE, actor, now=now,
                              name=server.name, outcome=found.outcome)  # fmt: skip
        elif actor == DRIFT_CHECK:
            await self._audit("custom_mcp.drift_check", McpVerdict.DONE, actor, now=now, name=server.name,
                              outcome=found.outcome)  # fmt: skip
        return found.outcome, status

    async def _run(self, server: CustomMcpRow, now: datetime) -> McpTest:
        key: SecretStr | None = None
        if self._keys is not None and server.id in await self.keys_saved():
            try:
                key = await self._keys(server.id).open()
            except SourceError:  # never tested without the key it needs: that would look like "needs a key"
                return McpTest(at=now, outcome=KEY_UNOPENED)
        try:
            listing = await self._tester(server.url, key)
        except SourceError as exc:
            return McpTest(at=now, outcome=_OUTCOMES.get(exc.reason_code, FAILED))
        return McpTest(
            at=now,
            outcome=LISTED,
            server_name=listing.server_name or None,
            tools=tuple(McpToolRow(name=t.name, description=t.description) for t in listing.tools),
            skipped=listing.skipped,
            fingerprint=listing.fingerprint,
        )

    @staticmethod
    def _judge(
        operation: Operation,
        principal: Principal,
        channel: Channel,
        now: datetime,
        *,
        step_up_at: datetime | None = None,
    ) -> McpVerdict | None:
        if not authorize(principal.role, operation, channel, step_up_at=step_up_at, now=now).allowed:
            return McpVerdict.NOT_ALLOWED
        return None

    @classmethod
    def _signed(
        cls, operation: Operation, principal: Principal, signed: datetime | None
    ) -> McpVerdict | None:
        """Judged at the moment ``principal``'s signature was checked; no signature, no change."""
        if signed is None:
            return McpVerdict.PASSKEY_FAILED
        return cls._judge(operation, principal, Channel.DASHBOARD, signed, step_up_at=signed)

    def _name_problem(self, name: str) -> McpVerdict | None:
        if not NAME_RULE.match(name):
            return McpVerdict.BAD_NAME
        if name in self._reserved:
            return McpVerdict.RESERVED_NAME
        return None

    async def _audit(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        verdict: McpVerdict,
        actor: str,
        *,
        now: datetime,
        name: str,
        outcome: str | None = None,
        extra: Mapping[str, int] | None = None,
    ) -> None:
        shown = name if NAME_RULE.match(name) else "(not a usable name)"
        say(
            self._log,
            "custom_mcp_decided",
            action=action,
            actor=actor,
            server=shown,
            verdict=verdict.value,
            outcome=outcome,
        )
        details: dict[str, str | int | bool | None] = {"verdict": verdict.value}
        if outcome is not None:
            details["outcome"] = outcome
        details.update(extra or {})
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=actor,
                action=action,
                outcome=AuditOutcome.ALLOW if verdict is McpVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                target_ref=f"custom_mcp:{shown}",
                details=details,
            )
        )
