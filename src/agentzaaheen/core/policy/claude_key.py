"""The Claude API key: sealed in the vault after Windows Hello, opened for one call at a time (ADR-033).

The key lives in the Agent Zaaheen workspace (the harness's own project; the
Chairman's choice, 25 Oct 2026) in the slot ``claude`` / ``api_key``. It is never
kept in a file or an environment variable.

Saving needs an admin or the owner, with their own passkey, to sign exactly this save: the challenge's
purpose names the workspace and a short hash of the key, so a signature made for
one key cannot save another. The database keeps only the vault's ciphertext; the
key is never logged, audited or shown again. Every save and every refusal is
audited (never the key).

This layer decides; it never touches the vault. Sealing and opening are done by
the broker's :class:`~agentzaaheen.core.broker.SealedSlot`, handed in as a
:class:`KeySlot`, so the web layer that uses this cannot reach the vault even
indirectly. Opening (:meth:`ClaudeKeyControl.key_source`) reads the key fresh for
each call, so a replaced key is used at once and nothing keeps a copy.

The OpenAI key (the chat's GPT, V1-REVIEW item 7) is saved on exactly the same
path, as another :class:`KeyKind`: its own slot ``openai`` / ``api_key``, its
own challenge purpose, audit action, log line and codes (``openai_key.*``).
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.passkey_approvals import PasskeyApprovals
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import AllSealedSecrets, Database

CONNECTOR = "claude"
NAME = "api_key"
KEY_PREFIX = "sk-ant-"
OPENAI_KEY_PREFIX = "sk-"
MAX_KEY_CHARS = 512
_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell keys apart, far too little to learn anything


@dataclass(frozen=True)
class KeyKind:
    """Which provider's key one control saves: its slot, how it is checked, and the names it goes by."""

    connector: str  # the vault slot's connector (its name is always ``api_key``)
    prefix: str  # every key of this provider starts with it
    not_prefix: str | None  # a key starting with this is another provider's (an OpenAI key is never sk-ant-)
    label: str  # the provider's name in a refusal's few words
    code: str  # the codes' and audit action's start: ``claude_key`` -> ``claude_key.saved``
    tag: str  # the challenge purpose's middle part: ``step:<tag>:...``
    log_event: str  # the plain-English line said for each decision


CLAUDE = KeyKind(
    connector=CONNECTOR,
    prefix=KEY_PREFIX,
    not_prefix=None,
    label="Claude",
    code="claude_key",
    tag="claude-key",
    log_event="claude_key_decided",
)
OPENAI = KeyKind(
    connector="openai",
    prefix=OPENAI_KEY_PREFIX,
    not_prefix=KEY_PREFIX,
    label="OpenAI",
    code="openai_key",
    tag="openai-key",
    log_event="openai_key_decided",
)


class ClaudeKeyVerdict(StrEnum):
    """How a save ended. Safe to log and show."""

    SAVED = "claude_key.saved"
    NEEDS_PASSKEY = "claude_key.needs_passkey"  # sign this exact save with Windows Hello, then send it again
    PASSKEY_FAILED = "claude_key.passkey_failed"
    NOT_ALLOWED = "claude_key.not_allowed"  # this person's role may not make this change
    BAD_KEY = "claude_key.bad_key"
    NO_VAULT = "claude_key.no_vault"  # the vault's master key file was not found at start


class KeySlot(Protocol):
    """One sealed credential slot (the broker's ``SealedSlot`` in real use)."""

    @property
    def ready(self) -> bool:
        """Whether the vault can seal and open (its master key file was found)."""
        ...

    async def save(self, secret: SecretStr) -> None:
        """Seal ``secret`` into the slot, replacing any older one."""
        ...

    async def open(self) -> SecretStr:
        """The secret for one use; raises ``SourceError`` when it cannot be opened."""
        ...


def key_problem(raw: str, kind: KeyKind = CLAUDE) -> str | None:
    """Why ``raw`` cannot be ``kind``'s API key, in a few words; ``None`` if it may be one."""
    if not raw:
        return "it is empty"
    if len(raw) > MAX_KEY_CHARS:
        return "it is too long"
    if not raw.isascii() or not raw.isprintable() or " " in raw:
        return "it contains spaces or control characters"
    if not raw.startswith(kind.prefix) or len(raw) == len(kind.prefix):
        return f"{kind.label} API keys start with {kind.prefix}"
    if kind.not_prefix is not None and raw.startswith(kind.not_prefix):
        return f"that is not an {kind.label} key"
    return None


def purpose(workspace_id: UUID, key: SecretStr, kind: KeyKind = CLAUDE) -> str:
    """The challenge's purpose: names this save of this key, so its signature fits nothing else."""
    digest = hashlib.sha256(key.get_secret_value().encode("utf-8")).hexdigest()[:_HASH_CHARS]
    return f"step:{kind.tag}:{workspace_id}:{digest}"


def verdict_code(verdict: ClaudeKeyVerdict, kind: KeyKind = CLAUDE) -> str:
    """The code a verdict goes by for ``kind`` (``openai_key.saved``); the Claude key's are the enum's own."""
    return f"{kind.code}.{verdict.name.lower()}"


@dataclass(frozen=True)
class ClaudeKeyStatus:
    """What the Customize page shows: never the key, only whether and when it was saved."""

    vault: bool
    saved: bool
    saved_at: datetime | None


class ClaudeKeyControl:
    """Save the Claude key (with a passkey step-up) and open it for one call. As the person acting.

    With ``kind=OPENAI`` it is the OpenAI key's control: the same path, the OpenAI key's slot and names.
    """

    def __init__(  # noqa: PLR0913  # the database, whose key, its slot, the passkey, the time, which key
        self,
        db: Database,
        tenant_id: UUID,
        workspace_id: UUID,
        *,
        slot: KeySlot,
        passkeys: PasskeyApprovals,
        clock: Callable[[], datetime],
        kind: KeyKind = CLAUDE,
    ) -> None:
        self._tenant = db.scoped(tenant_id)
        self._ledger = Ledger(db, tenant_id)
        self._workspace = workspace_id
        self._slot = slot
        self._passkeys = passkeys
        self._clock = clock
        self._kind = kind

    @property
    def kind(self) -> KeyKind:
        """Which provider's key this control saves."""
        return self._kind

    async def status(self) -> ClaudeKeyStatus:
        """Whether the vault is ready and a key is saved (read without opening it)."""
        saved = [
            cred.updated_at
            for cred in await AllSealedSecrets(self._tenant).dates()
            if (cred.slot.project_id, cred.slot.connector, cred.slot.name)
            == (self._workspace, self._kind.connector, NAME)
        ]
        return ClaudeKeyStatus(vault=self._slot.ready, saved=bool(saved), saved_at=max(saved, default=None))

    async def options(self, key: SecretStr) -> dict[str, Any]:
        """Options for Windows Hello to sign saving exactly ``key``; refused first if bad or no vault."""
        if not self._slot.ready:
            raise PasskeyError(verdict_code(ClaudeKeyVerdict.NO_VAULT, self._kind))
        if key_problem(key.get_secret_value(), self._kind) is not None:
            raise PasskeyError(verdict_code(ClaudeKeyVerdict.BAD_KEY, self._kind))
        return await self._passkeys.step_up_options(purpose(self._workspace, key, self._kind))

    async def save(
        self, key: SecretStr, credential: dict[str, Any] | None, *, principal: Principal
    ) -> ClaudeKeyVerdict:
        """Seal ``key`` once Windows Hello has signed this exact save; audited either way (never the key)."""
        now = self._clock()
        if not self._slot.ready:
            return await self._decided(ClaudeKeyVerdict.NO_VAULT, now, principal)
        if key_problem(key.get_secret_value(), self._kind) is not None:
            return await self._decided(ClaudeKeyVerdict.BAD_KEY, now, principal)
        if not may_on_dashboard(principal.role, Operation.SAVE_KEY, now):
            return await self._decided(ClaudeKeyVerdict.NOT_ALLOWED, now, principal)
        if credential is None:
            return ClaudeKeyVerdict.NEEDS_PASSKEY
        signed = purpose(self._workspace, key, self._kind)
        if await self._passkeys.step_up(signed, credential, by=principal) is None:
            return await self._decided(ClaudeKeyVerdict.PASSKEY_FAILED, now, principal)
        await self._slot.save(key)
        return await self._decided(ClaudeKeyVerdict.SAVED, now, principal)

    def key_source(self) -> Callable[[], Awaitable[SecretStr]]:
        """The door's key source: the sealed key, opened for one call (fails closed)."""
        return self._slot.open

    async def _decided(
        self, verdict: ClaudeKeyVerdict, now: datetime, principal: Principal
    ) -> ClaudeKeyVerdict:
        code = verdict_code(verdict, self._kind)
        say(get_logger("agentzaaheen.claude_key"), self._kind.log_event, verdict=code)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action=f"{self._kind.code}.save",
                outcome=AuditOutcome.ALLOW if verdict is ClaudeKeyVerdict.SAVED else AuditOutcome.DENY,
                reason_code=code,
                correlation_id=uuid4(),
                project_id=self._workspace,
                target_ref=f"credential:{self._kind.connector}:{NAME}",
            )
        )
        return verdict
