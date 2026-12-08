"""The Members page: who is in, invites, roles per scope, and disabling a person (ADR-042 slice 4).

Every change is checked against the access table (:mod:`.access`) with the
acting person's role **in the scope it touches** (:meth:`Principal.role_in`):
tenant-wide, or one workspace (the higher of their tenant role and their role
there). So a workspace's admin manages that workspace's members and viewers and
nothing else.

- **Invite** (``INVITE_PERSON``; an admin invite is ``CHANGE_ADMIN``, the
  owner's alone): with the inviter's own passkey, signed for exactly that role
  and scope. The link's token is 32 random bytes, shown once; only its SHA-256
  is kept. It lapses after 72 hours and works once. Nobody is invited as owner:
  an owner is made from someone already in (a role change, the owner's alone).
- **Revoke an invite** (``REVOKE_INVITE``): an admin in its scope, no passkey.
- **Change a role** in one scope, or take it away: giving a member or viewer
  role, or a higher one, is ``RAISE_ROLE`` (admin + passkey); a lower one or
  none is ``LOWER_ROLE`` (admin, no passkey); anything that gives, changes or
  takes away an admin or owner role is ``CHANGE_ADMIN`` (owner + passkey).
- **Disable a person** for good (``DISABLE_PERSON``, admin + passkey;
  ``CHANGE_ADMIN`` if they are an admin or owner anywhere). Never yourself.

The database keeps at least one active owner (migration 0035): a change that
would leave none is refused ``members.last_owner``.

**Accepting an invite** is open (the person has no account yet) and waits a
minute after 5 failures in 10 minutes. The person types a display name and
makes a new passkey on their device; the person, their membership and their
passkey are saved in one transaction that also marks the invite used. An
unknown, used, revoked or lapsed invite, or one whose inviter may no longer
give that role, gets one and the same answer (``invite.not_valid``), so the
answer never says which. Every decision is audited (``identity.invite_*``,
``identity.role_changed``, ``identity.user_disabled``); never the token.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, NoReturn, cast
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError, PasskeyUser, SignInWait
from agentzaaheen.core.policy.access import ACCESS, PEOPLE, Operation, Role
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.own_passkeys import cleaned_name
from agentzaaheen.core.policy.passkey_approvals import PasskeyApprovals
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard, principal_from
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    IDENTITY,
    AuditRow,
    Database,
    InviteRole,
    InviteRow,
    InviteRows,
    Joiner,
    MembershipRow,
    StoreError,
    StoreErrorCode,
    UserRow,
    UserRows,
)

INVITE_LIFETIME = timedelta(hours=72)
TOKEN_BYTES = 32
INVITE_ROLES: tuple[str, ...] = ("admin", "member", "viewer")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")  # 32 bytes, base64url without padding
_JOIN_WINDOW = timedelta(minutes=5)  # between the name and the new passkey
_MAX_JOINING = 32
_ADMINS = frozenset({"admin", "owner"})
FIRST_PASSKEY_NAME = "Passkey"


class MemberVerdict(StrEnum):
    """How a change on the Members page ended. Safe to log and show."""

    DONE = "members.done"
    NEEDS_PASSKEY = "members.needs_passkey"  # sign this exact change with Windows Hello, then send it again
    PASSKEY_FAILED = "members.passkey_failed"
    NOT_ALLOWED = "members.not_allowed"  # this person's role in that scope may not make this change
    UNKNOWN = "members.unknown"  # no such person, membership or pending invite
    BAD_ROLE = "members.bad_role"  # not a role that can be given there (an owner is tenant-wide only)
    LAST_OWNER = "members.last_owner"  # the tenant must keep at least one active owner
    NOT_YOURSELF = "members.not_yourself"  # nobody disables their own account
    UNCHANGED = "members.unchanged"  # they already have exactly that role there


class InviteCode(StrEnum):
    """Why accepting an invite did not go through. ``NOT_VALID`` is the same for every bad invite."""

    NOT_VALID = "invite.not_valid"
    BAD_NAME = "invite.bad_name"
    PASSKEY_FAILED = "invite.passkey_failed"
    WAIT = "invite.wait"  # too many failures: try again in a minute


@dataclass(frozen=True)
class MemberRole:
    """One role a person has: tenant-wide (``project_id`` None) or in one workspace."""

    project_id: UUID | None
    role: str
    granted_at: datetime


@dataclass(frozen=True)
class Person:
    """One person as the Members page shows them (``roles``: only those the viewer may see)."""

    user_id: UUID
    display_name: str
    disabled: bool
    roles: tuple[MemberRole, ...]


@dataclass(frozen=True)
class PendingInvite:
    """An invite still waiting to be used (never its token)."""

    invite_id: UUID
    role: str
    project_id: UUID | None
    created_by_name: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class MemberList:
    """The people and pending invites the acting person may see, and that person's own roles."""

    people: tuple[Person, ...]
    invites: tuple[PendingInvite, ...]
    you: Principal


@dataclass(frozen=True)
class InviteMade:
    """A new invite: its token is here once, for the link, and never kept or logged."""

    verdict: MemberVerdict
    invite_id: UUID | None = None
    token: str | None = None
    expires_at: datetime | None = None


def token_hash(token: str) -> bytes | None:
    """The SHA-256 of a link's token, or None if it is not one (43 base64url characters, 32 bytes)."""
    if not _TOKEN.fullmatch(token):
        return None
    try:
        raw = base64.urlsafe_b64decode(token + "=")
    except (binascii.Error, ValueError):  # pragma: no cover  # the pattern above lets only good ones by
        return None
    return hashlib.sha256(raw).digest() if len(raw) == TOKEN_BYTES else None


def new_token() -> tuple[str, bytes]:
    """A fresh token for a link, and the hash to keep."""
    raw = secrets.token_bytes(TOKEN_BYTES)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii"), hashlib.sha256(raw).digest()


def _scope_word(project_id: UUID | None) -> str:
    return "tenant" if project_id is None else str(project_id)


def invite_purpose(role: str, project_id: UUID | None) -> str:
    """The step-up that makes exactly this invite (this role, this scope)."""
    return f"step:invite:{role}:{_scope_word(project_id)}"


def role_purpose(user_id: UUID, project_id: UUID | None, role: str | None) -> str:
    """The step-up that gives ``user_id`` exactly ``role`` in one scope (``none``: takes it away)."""
    return f"step:role:{user_id}:{_scope_word(project_id)}:{role or 'none'}"


def disable_purpose(user_id: UUID) -> str:
    """The step-up that disables exactly this person."""
    return f"step:disable:{user_id}"


def _invite_op(role: str) -> Operation:
    return Operation.CHANGE_ADMIN if role == "admin" else Operation.INVITE_PERSON


def role_op(current: str | None, wanted: str | None) -> Operation:
    """Which operation moves a person's role in one scope from ``current`` to ``wanted`` (None: no role)."""
    if {current, wanted} & _ADMINS:
        return Operation.CHANGE_ADMIN
    if wanted is None:
        return Operation.LOWER_ROLE
    if current is None or PEOPLE.index(Role(wanted)) > PEOPLE.index(Role(current)):
        return Operation.RAISE_ROLE
    return Operation.LOWER_ROLE


def _may(by: Principal, op: Operation, scope: UUID | None, now: datetime) -> bool:
    """Whether ``by``'s role in ``scope`` may do ``op`` on the dashboard (with a passkey signed now)."""
    role = by.role_in(scope)
    return role is not None and may_on_dashboard(role, op, now)


class Members:
    """The Members page and the invite door, for one tenant; acts as the signed-in person."""

    def __init__(
        self, db: Database, tenant_id: UUID, *, passkeys: PasskeyApprovals, clock: Callable[[], datetime]
    ) -> None:
        self._users = UserRows(db.scoped(tenant_id))
        self._invites = InviteRows(db.scoped(tenant_id))
        self._ledger = Ledger(db, tenant_id)
        self._passkeys = passkeys
        self._clock = clock
        self._wait = SignInWait(clock)  # 5 failed accepts in 10 minutes, then a minute's wait
        self._joining: dict[bytes, tuple[UUID, str, datetime]] = {}  # token hash -> (new id, name, until)

    @property
    def site_origin(self) -> str:
        """Where the dashboard is opened, and so where an invite's link (and its new passkey) works."""
        return self._passkeys.site.origin

    # ---- the page

    async def listed(self, by: Principal) -> MemberList:
        """The people and invites ``by`` may see: all of them with a tenant role, else their workspaces'."""
        now = self._clock()
        users = await self._users.users()
        memberships = await self._users.active_memberships()
        names = {f"user:{u.user_id}": u.display_name for u in users}
        people = [self._person(u, memberships, by) for u in users]
        invites = tuple(
            PendingInvite(
                i.invite_id, i.role, i.project_id, names.get(i.created_by, ""), i.created_at, i.expires_at
            )
            for i in await self._invites.pending(now)
            if _may(by, Operation.REVOKE_INVITE, i.project_id, now)
        )
        shown = tuple(p for p in people if by.tenant_role is not None or p.roles)
        return MemberList(people=shown, invites=invites, you=by)

    @staticmethod
    def _person(user: UserRow, memberships: list[MembershipRow], by: Principal) -> Person:
        roles = tuple(
            MemberRole(m.project_id, m.role, m.granted_at)
            for m in memberships
            if m.user_id == user.user_id
            and (by.tenant_role is not None or (m.project_id is not None and by.sees(m.project_id)))
        )
        return Person(user.user_id, user.display_name, user.disabled_at is not None, roles)

    # ---- invites

    async def invite_options(self, by: Principal, role: str, project_id: UUID | None) -> dict[str, Any]:
        """Options for the step-up that makes exactly this invite; refused if ``by`` may not make it."""
        if role not in INVITE_ROLES:
            raise PasskeyError(MemberVerdict.BAD_ROLE.value)
        if not _may(by, _invite_op(role), project_id, self._clock()):
            raise PasskeyError(MemberVerdict.NOT_ALLOWED.value)
        return await self._passkeys.step_up_options(invite_purpose(role, project_id), by)

    async def invite(
        self, by: Principal, role: str, project_id: UUID | None, credential: dict[str, Any] | None
    ) -> InviteMade:
        """Make an invite once ``by``'s own passkey signed exactly it; its token comes back once."""
        now = self._clock()
        if role not in INVITE_ROLES:
            return InviteMade(await self._refused("identity.invite_created", MemberVerdict.BAD_ROLE, by, now))
        if not _may(by, _invite_op(role), project_id, now):
            return InviteMade(
                await self._refused("identity.invite_created", MemberVerdict.NOT_ALLOWED, by, now)
            )
        if credential is None:
            return InviteMade(MemberVerdict.NEEDS_PASSKEY)
        signed = await self._passkeys.step_up(invite_purpose(role, project_id), credential, by=by)
        if signed is None:
            return InviteMade(
                await self._refused("identity.invite_created", MemberVerdict.PASSKEY_FAILED, by, now)
            )
        token, hashed = new_token()
        row = InviteRow(
            invite_id=uuid4(),
            role=cast("InviteRole", role),
            project_id=project_id,
            token_sha256=hashed,
            created_by=by.actor,
            created_at=now,
            expires_at=now + INVITE_LIFETIME,
        )
        await self._invites.add(row)
        await self._ledger.record(
            self._draft("identity.invite_created", MemberVerdict.DONE, by.actor, now, row.invite_id, row)
        )
        say(get_logger("agentzaaheen.members"), "invite_created", role=role, actor=by.actor)
        return InviteMade(MemberVerdict.DONE, row.invite_id, token, row.expires_at)

    async def revoke_invite(self, by: Principal, invite_id: UUID) -> MemberVerdict:
        """Revoke a pending invite in a scope ``by`` is an admin of."""
        now = self._clock()
        found = await self._invites.get(invite_id)
        if found is None or not found.pending(now):
            return await self._refused("identity.invite_revoked", MemberVerdict.UNKNOWN, by, now)
        if not _may(by, Operation.REVOKE_INVITE, found.project_id, now):
            return await self._refused("identity.invite_revoked", MemberVerdict.NOT_ALLOWED, by, now)
        draft = self._draft("identity.invite_revoked", MemberVerdict.DONE, by.actor, now, invite_id, found)
        if not await self._invites.revoke(invite_id, by=by.actor, at=now, audit=self._ledger.chained(draft)):
            return await self._refused("identity.invite_revoked", MemberVerdict.UNKNOWN, by, now)
        return self._said("identity.invite_revoked", MemberVerdict.DONE)

    # ---- roles

    async def _current(self, user_id: UUID, project_id: UUID | None) -> tuple[UserRow | None, str | None]:
        user = await self._users.get(user_id)
        if user is None:
            return None, None
        active = [
            m.role
            for m in await self._users.memberships(user_id)
            if m.revoked_at is None and m.project_id == project_id
        ]
        return user, (active[0] if active else None)

    async def role_options(
        self, by: Principal, user_id: UUID, project_id: UUID | None, role: str | None
    ) -> dict[str, Any]:
        """Options for the step-up that gives ``user_id`` exactly ``role`` in one scope."""
        _, current = await self._current(user_id, project_id)
        if not _may(by, role_op(current, role), project_id, self._clock()):
            raise PasskeyError(MemberVerdict.NOT_ALLOWED.value)
        return await self._passkeys.step_up_options(role_purpose(user_id, project_id, role), by)

    async def change_role(  # noqa: PLR0911  # one return per rule, read top to bottom
        self,
        by: Principal,
        user_id: UUID,
        project_id: UUID | None,
        role: str | None,
        credential: dict[str, Any] | None,
    ) -> MemberVerdict:
        """Give ``user_id`` the role ``role`` in one scope (None: take their role there away)."""
        now, action = self._clock(), "identity.role_changed"
        if role is not None and (role not in (*INVITE_ROLES, "owner") or (role == "owner" and project_id)):
            return await self._refused(action, MemberVerdict.BAD_ROLE, by, now)
        user, current = await self._current(user_id, project_id)
        if user is None or user.disabled_at is not None or (role is None and current is None):
            return await self._refused(action, MemberVerdict.UNKNOWN, by, now)
        if current == role:
            return MemberVerdict.UNCHANGED
        op = role_op(current, role)
        if not _may(by, op, project_id, now):
            return await self._refused(action, MemberVerdict.NOT_ALLOWED, by, now)
        if ACCESS[op].step_up:
            if credential is None:
                return MemberVerdict.NEEDS_PASSKEY
            if (
                await self._passkeys.step_up(role_purpose(user_id, project_id, role), credential, by=by)
                is None
            ):
                return await self._refused(action, MemberVerdict.PASSKEY_FAILED, by, now)
        draft = self._draft(
            action, MemberVerdict.DONE, by.actor, now, None, None, target=f"user:{user_id}",
            extra={"scope": _scope_word(project_id), "from": current or "none", "to": role or "none"},
        )  # fmt: skip
        try:
            await self._users.change(
                user_id, project_id, cast("Any", role), by=by.actor, at=now, audit=self._ledger.chained(draft)
            )
        except StoreError as exc:
            if exc.code is not StoreErrorCode.REJECTED:  # pragma: no cover  # the database is down
                raise
            return await self._refused(action, MemberVerdict.LAST_OWNER, by, now)
        return self._said(action, MemberVerdict.DONE)

    # ---- disabling

    async def disable_options(self, by: Principal, user_id: UUID) -> dict[str, Any]:
        """Options for the step-up that disables exactly this person."""
        op = await self._disable_op(user_id)
        if by.user_id == user_id or not _may(by, op, None, self._clock()):
            raise PasskeyError(MemberVerdict.NOT_ALLOWED.value)
        return await self._passkeys.step_up_options(disable_purpose(user_id), by)

    async def _disable_op(self, user_id: UUID) -> Operation:
        roles = {m.role for m in await self._users.memberships(user_id) if m.revoked_at is None}
        return Operation.CHANGE_ADMIN if roles & _ADMINS else Operation.DISABLE_PERSON

    async def disable(  # noqa: PLR0911  # one return per rule, read top to bottom
        self, by: Principal, user_id: UUID, credential: dict[str, Any] | None
    ) -> MemberVerdict:
        """Disable ``user_id`` for good, once ``by``'s own passkey signed exactly that."""
        now, action = self._clock(), "identity.user_disabled"
        if by.user_id == user_id:
            return await self._refused(action, MemberVerdict.NOT_YOURSELF, by, now)
        user = await self._users.get(user_id)
        if user is None or user.disabled_at is not None:
            return await self._refused(action, MemberVerdict.UNKNOWN, by, now)
        if not _may(by, await self._disable_op(user_id), None, now):
            return await self._refused(action, MemberVerdict.NOT_ALLOWED, by, now)
        if credential is None:
            return MemberVerdict.NEEDS_PASSKEY
        if await self._passkeys.step_up(disable_purpose(user_id), credential, by=by) is None:
            return await self._refused(action, MemberVerdict.PASSKEY_FAILED, by, now)
        draft = self._draft(action, MemberVerdict.DONE, by.actor, now, None, None, target=f"user:{user_id}")
        try:
            done = await self._users.disable_with(user_id, at=now, audit=self._ledger.chained(draft))
        except StoreError as exc:  # pragma: no cover  # the disabler is an owner too, so one stays
            if exc.code is not StoreErrorCode.REJECTED:
                raise
            return await self._refused(action, MemberVerdict.LAST_OWNER, by, now)
        if not done:  # pragma: no cover  # only a disable racing this one
            return await self._refused(action, MemberVerdict.UNKNOWN, by, now)
        return self._said(action, MemberVerdict.DONE)

    # ---- accepting an invite (open: the person has no account yet)

    async def _inviter_may(self, invite: InviteRow) -> bool:
        """Whether whoever made ``invite`` may still give that role there (not disabled, not demoted)."""
        try:
            inviter = UUID(invite.created_by.removeprefix("user:"))
        except ValueError:  # pragma: no cover  # the database keeps only user:<uuid> here
            return False
        user = await self._users.get(inviter)
        if user is None or user.disabled_at is not None:
            return False
        principal = principal_from(inviter, await self._users.memberships(inviter))
        return principal is not None and _may(
            principal, _invite_op(invite.role), invite.project_id, self._clock()
        )

    async def _still_good(self, hashed: bytes | None) -> InviteRow | None:
        invite = None if hashed is None else await self._invites.by_token(hashed)
        if invite is None or not invite.pending(self._clock()) or not await self._inviter_may(invite):
            return None
        return invite

    async def accept_options(self, token: str, display_name: str) -> dict[str, Any]:
        """Options to make the new person's passkey on this device, if ``token`` names a good invite.

        Raises :class:`PasskeyError` with an :class:`InviteCode`.
        """
        if self._wait.waiting():
            raise PasskeyError(InviteCode.WAIT.value)
        name = cleaned_name(display_name)
        if name is None:  # checked before the token, so it says nothing about the invite
            raise PasskeyError(InviteCode.BAD_NAME.value)
        hashed = token_hash(token)
        if hashed is None or await self._still_good(hashed) is None:
            await self._accept_failed(InviteCode.NOT_VALID)
        now, user_id = self._clock(), uuid4()
        if len(self._joining) >= _MAX_JOINING and hashed not in self._joining:
            del self._joining[min(self._joining, key=lambda k: self._joining[k][2])]
        self._joining[hashed] = (user_id, name, now + _JOIN_WINDOW)
        return self._passkeys.add_options(PasskeyUser.of(user_id, name), user_id, [])

    async def accept(self, token: str, credential: dict[str, Any]) -> UUID:
        """Add the new person with their passkey and membership, all at once; whose id it is (to sign in).

        Raises :class:`PasskeyError` with an :class:`InviteCode`.
        """
        if self._wait.waiting():
            raise PasskeyError(InviteCode.WAIT.value)
        now = self._clock()
        hashed = token_hash(token)
        joining = None if hashed is None else self._joining.pop(hashed, None)
        if hashed is None or joining is None or now > joining[2]:
            await self._accept_failed(InviteCode.NOT_VALID)
        user_id, name, _ = joining
        try:
            made = self._passkeys.made(user_id, credential, now, FIRST_PASSKEY_NAME)
        except PasskeyError:
            await self._accept_failed(InviteCode.PASSKEY_FAILED)
        if await self._still_good(hashed) is None:
            await self._accept_failed(InviteCode.NOT_VALID)
        actor = f"user:{user_id}"

        def audit(invite: InviteRow) -> Callable[[AuditRow | None], AuditRow]:
            return self._ledger.chained(
                self._draft(
                    "identity.invite_accepted", MemberVerdict.DONE, actor, now, invite.invite_id, invite
                )
            )

        accepted = await self._invites.accept(hashed, Joiner(user_id, name, made), at=now, audit=audit)
        if accepted is None:  # used, revoked or lapsed meanwhile, or this passkey is already kept
            await self._accept_failed(InviteCode.NOT_VALID)
        self._wait.succeeded()
        say(get_logger("agentzaaheen.members"), "invite_accepted", actor=actor)
        return user_id

    async def _accept_failed(self, code: InviteCode) -> NoReturn:
        """Audit one failed accept (never the token), count it toward the wait, and refuse."""
        log = get_logger("agentzaaheen.members")
        say(log, "invite_decided", action="identity.invite_accepted", verdict=code.value)
        await self._ledger.record(
            AuditDraft(
                at=self._clock(),
                actor=IDENTITY,
                action="identity.invite_refused",
                outcome=AuditOutcome.DENY,
                reason_code=code.value,
                correlation_id=uuid4(),
            )
        )
        if self._wait.failed():
            say(log, "invite_waiting")
        raise PasskeyError(code.value)

    # ---- records

    @staticmethod
    def _draft(  # noqa: PLR0913, PLR0917  # what, how, who, when, and what it was about
        action: str,
        verdict: MemberVerdict,
        actor: str,
        now: datetime,
        invite_id: UUID | None,
        invite: InviteRow | None,
        *,
        target: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> AuditDraft:
        details: dict[str, str] = dict(extra or {})
        if invite is not None:
            details |= {"role": invite.role, "scope": _scope_word(invite.project_id)}
        return AuditDraft(
            at=now,
            actor=actor,
            action=action,
            outcome=AuditOutcome.ALLOW if verdict is MemberVerdict.DONE else AuditOutcome.DENY,
            reason_code=verdict.value,
            correlation_id=uuid4(),
            target_ref=target or (None if invite_id is None else f"invite:{invite_id}"),
            details=cast("Any", details),
        )

    @staticmethod
    def _said(action: str, verdict: MemberVerdict) -> MemberVerdict:
        say(get_logger("agentzaaheen.members"), "members_decided", action=action, verdict=verdict.value)
        return verdict

    async def _refused(
        self, action: str, verdict: MemberVerdict, by: Principal, now: datetime
    ) -> MemberVerdict:
        await self._ledger.record(self._draft(action, verdict, by.actor, now, None, None, target=by.actor))
        return self._said(action, verdict)
