"""A person's own passkeys: list, add, rename and remove them (ADR-042 slice 3, "Your passkeys").

Each person may keep up to 10 active passkeys, one per device, so losing a
device never locks them out. Everything here acts on the **signed-in person's
own** passkeys and nobody else's (an owner revokes another person's passkeys
only through recovery, at the host's terminal):

- **Add** (``ADD_PASSKEY``): first a step-up signed with one of their existing
  passkeys (``step:passkey:add:<user>``), which opens a two-minute challenge to
  make the new one on this device (their existing passkeys are not made again).
  The new one is kept only within 15 minutes of that step-up.
- **Remove** (``REMOVE_PASSKEY``): a step-up signed with a **different**
  passkey of theirs (the same one is refused ``passkey.same_key``), so a
  stolen device cannot remove the others; their last one is refused
  ``passkey.last_one`` (the database refuses it too, at commit).
- **Rename** (``RENAME_PASSKEY``): no step-up; a name opens and closes nothing.

Every person, a viewer too, may do these (the access table's own-account
rule). Every change and refusal is audited with the person as ``user:<uuid>``
and the passkey as a short hash of its credential id (never the id itself in
a log line). The list also says whether to nag: a sole owner with only one
passkey should add a second.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError, PasskeyUser, credential_id_of, credential_ref
from agentzaaheen.core.policy.access import Channel, Operation, Role, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.passkey_approvals import PasskeyApprovals
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    MAX_PASSKEYS,
    Database,
    PasskeyRows,
    StoreError,
    StoreErrorCode,
    UserRows,
)

MAX_NAME_CHARS = 60
_HASH_CHARS = 16
_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})  # control, format (incl. bidi), unassigned


class PasskeyVerdict(StrEnum):
    """How a change to a person's own passkeys ended. Safe to log and show."""

    DONE = "passkeys.done"
    NEEDS_PASSKEY = "passkeys.needs_passkey"  # sign it with Windows Hello, then send it again
    PASSKEY_FAILED = "passkeys.passkey_failed"
    NOT_ALLOWED = "passkeys.not_allowed"  # this principal has no account of its own (a system actor)
    UNKNOWN = "passkeys.unknown"  # not one of this person's active passkeys
    BAD_NAME = "passkeys.bad_name"
    TOO_MANY = "passkeys.too_many"  # already 10 active
    NOT_SAVED = "passkeys.not_saved"  # this very passkey is already kept
    SAME_KEY = "passkey.same_key"  # removing a passkey needs a step-up with a different one
    LAST_ONE = "passkey.last_one"  # a person's last passkey cannot be removed


@dataclass(frozen=True)
class OwnPasskey:
    """One of a person's passkeys as their page shows it (``ref``: its public credential id, base64url)."""

    ref: str
    name: str
    added_at: datetime
    last_used_at: datetime | None
    here: bool  # made for this host name (it works on this page)
    site: str = "localhost"  # the host name it was made at, and works at only (ADR-042 §8)


@dataclass(frozen=True)
class PasskeyList:
    """A person's passkeys, oldest first, and whether to nag them to add a second (a sole owner with one)."""

    passkeys: tuple[OwnPasskey, ...]
    add_a_second: bool
    most: int = MAX_PASSKEYS


def cleaned_name(name: str) -> str | None:
    """``name`` with spaces trimmed from its ends, or None if it breaks the rules (1-60, nothing hidden)."""
    trimmed = name.strip()
    if not 1 <= len(trimmed) <= MAX_NAME_CHARS:
        return None
    if any(unicodedata.category(ch) in _REFUSED_CATEGORIES for ch in trimmed):
        return None
    return trimmed


def short_hash(credential_id: bytes) -> str:
    """A short hash naming one passkey in a purpose or an audit entry (never its credential id)."""
    return hashlib.sha256(credential_id).hexdigest()[:_HASH_CHARS]


def add_purpose(user_id: UUID) -> str:
    """The step-up that lets ``user_id`` add a passkey."""
    return f"step:passkey:add:{user_id}"


def remove_purpose(credential_id: bytes) -> str:
    """The step-up that removes exactly this passkey."""
    return f"step:passkey:remove:{short_hash(credential_id)}"


class OwnPasskeys:
    """The signed-in person's own passkeys, changed only by them (and checked with their own passkeys)."""

    def __init__(
        self, db: Database, tenant_id: UUID, *, passkeys: PasskeyApprovals, clock: Callable[[], datetime]
    ) -> None:
        self._rows = PasskeyRows(db.scoped(tenant_id))
        self._users = UserRows(db.scoped(tenant_id))
        self._ledger = Ledger(db, tenant_id)
        self._passkeys = passkeys
        self._clock = clock
        self._stepped: dict[UUID, datetime] = {}  # each person's step-up to add, until the add uses it

    async def listed(self, by: Principal) -> PasskeyList:
        """``by``'s active passkeys, oldest first, and whether to nag them to add a second."""
        user_id = _person(by)
        rows = await self._rows.of_user(user_id)
        rp_id = self._passkeys.site.rp_id
        sole = by.role is Role.OWNER and len(await self._users.owners()) == 1
        return PasskeyList(
            passkeys=tuple(
                OwnPasskey(
                    credential_ref(r.credential_id),
                    r.name,
                    r.created_at,
                    r.last_used_at,
                    r.rp_id == rp_id,
                    site=r.rp_id,
                )
                for r in rows
            ),
            add_a_second=sole and len(rows) == 1,
        )

    # ---- add: a step-up with an existing passkey, then the new one made on this device

    async def add_step_up_options(self, by: Principal) -> dict[str, Any]:
        """Options for the step-up that lets ``by`` add a passkey (their own passkeys offered)."""
        user_id = await self._may_add(by)
        return await self._passkeys.step_up_options(add_purpose(user_id), by)

    async def add_options(self, by: Principal, credential: dict[str, Any] | None) -> dict[str, Any]:
        """Options to make the new passkey, once ``credential`` (a step-up for adding) checks out.

        Raises :class:`PasskeyError` with ``passkeys.needs_passkey`` until it is sent.
        """
        user_id = await self._may_add(by)
        if credential is None:
            raise PasskeyError(PasskeyVerdict.NEEDS_PASSKEY.value)
        signed = await self._passkeys.signed_step_up(add_purpose(user_id), credential, by=by)
        if signed is None:
            await self._decided("passkey.add", PasskeyVerdict.PASSKEY_FAILED, by)
            raise PasskeyError(PasskeyVerdict.PASSKEY_FAILED.value)
        self._stepped[user_id] = signed.at
        user = await self._users.get(user_id)
        existing = [r.credential_id for r in await self._rows.of_user(user_id)]
        return self._passkeys.add_options(
            PasskeyUser.of(user_id, user.display_name if user else "Agent Zaaheen"), user_id, existing
        )

    async def add(self, by: Principal, name: str, credential: dict[str, Any]) -> PasskeyVerdict:
        """Keep the new passkey made on this device as ``name``; within 15 minutes of the step-up."""
        now = self._clock()
        user_id = _person(by)
        named = cleaned_name(name)
        if named is None:
            return await self._decided("passkey.add", PasskeyVerdict.BAD_NAME, by)
        stepped = self._stepped.pop(user_id, None)
        decision = authorize(by.role, Operation.ADD_PASSKEY, Channel.DASHBOARD, step_up_at=stepped, now=now)
        if not decision.allowed:  # no step-up for adding, or an older one than 15 minutes
            return await self._decided("passkey.add", PasskeyVerdict.NEEDS_PASSKEY, by)
        try:
            row = self._passkeys.made(user_id, credential, now, named)
        except PasskeyError:
            return await self._decided("passkey.add", PasskeyVerdict.PASSKEY_FAILED, by)
        try:
            added = await self._rows.add(row, user_id)
        except StoreError as exc:
            if exc.code is not StoreErrorCode.REJECTED:  # pragma: no cover  # the database is down: say so
                raise
            # An 11th that raced past the count: the database refused it.
            return await self._decided("passkey.add", PasskeyVerdict.TOO_MANY, by)
        if not added:
            return await self._decided("passkey.add", PasskeyVerdict.NOT_SAVED, by)
        return await self._decided("passkey.add", PasskeyVerdict.DONE, by, row.credential_id)

    async def _may_add(self, by: Principal) -> UUID:
        """``by``'s id if they may add a passkey now (fewer than 10); every person may (the access table)."""
        user_id = _person(by)
        if len(await self._rows.of_user(user_id)) >= MAX_PASSKEYS:
            raise PasskeyError(PasskeyVerdict.TOO_MANY.value)
        return user_id

    # ---- remove: a step-up with a different passkey; never the last one

    async def _target(self, by: Principal, ref: str) -> tuple[UUID, bytes]:
        """``by``'s id and the credential id of their passkey ``ref``; refused if not theirs or the last."""
        user_id = _person(by)
        credential_id = credential_id_of({"rawId": ref})
        rows = await self._rows.of_user(user_id)
        if credential_id is None or all(r.credential_id != credential_id for r in rows):
            raise PasskeyError(PasskeyVerdict.UNKNOWN.value)
        if len(rows) == 1:
            raise PasskeyError(PasskeyVerdict.LAST_ONE.value)
        return user_id, credential_id

    async def remove_options(self, by: Principal, ref: str) -> dict[str, Any]:
        """Options for the step-up that removes passkey ``ref``; only ``by``'s *other* passkeys offered."""
        _, credential_id = await self._target(by, ref)
        purpose = remove_purpose(credential_id)
        return await self._passkeys.step_up_options(purpose, by, leave_out=credential_id)

    async def remove(self, by: Principal, ref: str, credential: dict[str, Any] | None) -> PasskeyVerdict:
        """Revoke ``by``'s passkey ``ref`` once a *different* passkey of theirs signed for it.

        The step-up is checked just now, so it is fresh (the access table's 15 minutes) by construction.
        """
        now = self._clock()
        try:
            user_id, credential_id = await self._target(by, ref)
        except PasskeyError as exc:
            return await self._decided("passkey.remove", PasskeyVerdict(exc.code), by)
        if credential is None:
            return PasskeyVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.signed_step_up(remove_purpose(credential_id), credential, by=by)
        if signed is None:
            return await self._decided("passkey.remove", PasskeyVerdict.PASSKEY_FAILED, by, credential_id)
        if signed.credential_id == credential_id:
            return await self._decided("passkey.remove", PasskeyVerdict.SAME_KEY, by, credential_id)
        # Only a removal racing this one can make the revoke find nothing (it went) or the last one (the
        # database refuses it at commit; tests/integration/test_own_passkeys.py races the store itself).
        try:
            revoked = await self._rows.revoke(credential_id, user_id, now)
        except StoreError as exc:  # pragma: no cover  # a race only
            if exc.code is not StoreErrorCode.REJECTED:
                raise
            return await self._decided("passkey.remove", PasskeyVerdict.LAST_ONE, by, credential_id)
        verdict = PasskeyVerdict.DONE if revoked else PasskeyVerdict.UNKNOWN
        return await self._decided("passkey.remove", verdict, by, credential_id)

    # ---- rename: no step-up

    async def rename(self, by: Principal, ref: str, name: str) -> PasskeyVerdict:
        """Rename ``by``'s passkey ``ref``."""
        user_id = _person(by)
        named = cleaned_name(name)
        if named is None:
            return await self._decided("passkey.rename", PasskeyVerdict.BAD_NAME, by)
        credential_id = credential_id_of({"rawId": ref})
        renamed = credential_id is not None and await self._rows.rename(credential_id, user_id, named)
        verdict = PasskeyVerdict.DONE if renamed else PasskeyVerdict.UNKNOWN
        return await self._decided("passkey.rename", verdict, by, credential_id if renamed else None)

    async def _decided(
        self, action: str, verdict: PasskeyVerdict, by: Principal, credential_id: bytes | None = None
    ) -> PasskeyVerdict:
        say(get_logger("agentzaaheen.passkey"), "own_passkey_decided", action=action, verdict=verdict.value)
        await self._ledger.record(
            AuditDraft(
                at=self._clock(),
                actor=by.actor,
                action=action,
                outcome=AuditOutcome.ALLOW if verdict is PasskeyVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                target_ref=by.actor,
                details={} if credential_id is None else {"passkey": short_hash(credential_id)},
            )
        )
        return verdict


def _person(by: Principal) -> UUID:
    """The signed-in person's id; a system actor has no passkeys of its own."""
    if by.user_id is None:
        raise PasskeyError(PasskeyVerdict.NOT_ALLOWED.value)
    return by.user_id
