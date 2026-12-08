"""Setting up passkeys, recovering an owner, and approving and signing in with them (ADR-SEC-007, ADR-042).

Set-up with a code works only while the dashboard was started with a one-time
code (``--recover-owner``, or its old name ``--enrol-passkey``; it must be sent
back); five wrong codes at one host close it there until the next start. With no passkey yet it
sets up the first one. Once passkeys exist it is **recovery** (ADR-042 §10):
the start-up code printed at the host's terminal stays the root of trust, so
it adds a new passkey for an owner and, unless the start said to keep them,
revokes that owner's other passkeys, all in one transaction with its audit
entry ``identity.recovered`` (actor ``system:identity``, target
``user:<uuid>``). On a fresh install, where no passkey exists yet, the laptop
dashboard may also set up the *first* one with no code (ADR-SEC-015): only
while none is active, only from its own page; two tries at once cannot both
win (the store checks under the identity lock), and it never replaces a
passkey, so recovery still needs the code.

A person may keep several passkeys, one per device (ADR-042 §6, managed by
:class:`~agentzaaheen.core.policy.own_passkeys.OwnPasskeys`). Every signed
answer names its credential id; the passkey is looked up by it among the
tenant's active passkeys, and counts only if it was made for this host
(``rp_id``). The host is the one the request came through (ADR-042 §8): this
computer's ``localhost``, or the owner's https site address
(:func:`~agentzaaheen.core.auth.current_site`); outside a request, localhost.
Each host keeps its own open challenges, so one made at one host is never
answered at the other. The first passkey, with a code or without, is made only
at localhost: never at the site address. Signing in offers no list (discoverable passkeys: the device
shows its own); a step-up may list the acting person's own passkeys.

Approving: a challenge is issued for one request only, the browser has Windows
Hello sign it, and the signed answer is checked here with the stored public
key. Only then is ``RegistryControl.approve`` called, with the time of that
check as the step-up. Signing in to the dashboard is the same check for the
purpose ``signin`` (ADR-SEC-010). Every set-up, recovery, approval, sign-in,
sign-out and failed check is audited (never the credential, the signature, the
challenge or a session token).

Each check knows **who signed**: the user the passkey belongs to. Signing in
says who is signed in; a step-up or an approval counts only when the person
who signed is the one acting (:class:`Principal`), else it is refused
``step_up.other_user``. Audit entries name that person ``user:<uuid>``; a check
that failed before anyone was known names ``system:passkey``.
"""

from __future__ import annotations

import asyncio
import hmac
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID, uuid4

from agentzaaheen.core.auth import (
    ADD,
    FIRST_RUN,
    SIGN_IN,
    Challenges,
    KnownPasskey,
    NewPasskey,
    PasskeyError,
    PasskeyUser,
    SignInWait,
    Site,
    approve_options,
    challenge_of,
    credential_id_of,
    current_site,
    enrol_options,
    is_local,
    verify_approval,
    verify_enrol,
)
from agentzaaheen.core.policy.access import Channel
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import OTHER_USER, Principal, principal_of
from agentzaaheen.core.policy.registry_control import RegistryControl, Verdict
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import IDENTITY, AuditRow, Database, PasskeyRow, PasskeyRows, UserRows

MAX_WRONG_CODES = 5
NOBODY = "system:passkey"  # the audit actor when a check failed before anyone was known
ENROL = "enrol"
FIRST_RUN_CLOSED = "passkey.first_run_closed"
FIRST_RUN_WAIT = "passkey.first_run_wait"
FIRST_AT_LOCALHOST = "passkey.first_at_localhost"  # the tenant's first passkey is made at localhost only
NOT_AN_OWNER = "passkey.not_an_owner"  # --recover-owner named someone who is not an active owner
OTHER_HOST = "passkey.other_host"  # the passkey was made for another host name (ADR-042 §8)
RECOVERED = "identity.recovered"
NEW_OWNER_NAME = "Agent Zaaheen owner"  # what the device calls a passkey made before its owner exists


@dataclass(frozen=True)
class PasskeyOverview:
    """How the passkeys stand: whether any exists (and the newest since when), which set-up is open now."""

    enrolled: bool
    enrolment_open: bool  # set-up or recovery with the start-up code
    first_run_open: bool  # the first passkey, with no code (none exists yet, ADR-SEC-015)
    set_up_at: datetime | None  # when the newest active passkey was added
    keeps_others: bool = False  # recovery adds a passkey and keeps the owner's others


@dataclass(frozen=True)
class SignedStepUp:
    """A good step-up: when it was checked, and which passkey (credential id) signed it."""

    at: datetime
    credential_id: bytes


def _actor(user_id: UUID | None) -> str:
    return NOBODY if user_id is None else f"user:{user_id}"


def _known(row: PasskeyRow) -> KnownPasskey:
    return KnownPasskey(row.credential_id, row.public_key, row.sign_count)


class PasskeyApprovals:
    """One tenant's passkeys: set up, recover, and use them for each approval, as the person who signs."""

    def __init__(  # noqa: PLR0913  # the database, tenant, switches, site, and how set-up and time work
        self,
        db: Database,
        tenant_id: UUID,
        control: RegistryControl,
        site: Site,
        *,
        enrol_code: str | None,
        clock: Callable[[], datetime],
        first_run: bool = False,
        recover_user: UUID | None = None,
        keep_others: bool = False,
    ) -> None:
        """``first_run``: the first passkey may be set up with no code while none exists (laptop only).

        ``recover_user``: the owner recovery with the code is for (default: the tenant's first owner);
        ``keep_others``: recovery keeps that owner's other passkeys instead of revoking them.
        """
        self._db = db
        self._rows = PasskeyRows(db.scoped(tenant_id))
        self._users = UserRows(db.scoped(tenant_id))
        self._ledger = Ledger(db, tenant_id)
        self._tenant = tenant_id
        self._control = control
        self._site = site
        self._code = enrol_code
        self._recover_user = recover_user
        self._keep_others = keep_others
        self._wrong: dict[str, int] = {}  # wrong codes per host: 5 at the site never close localhost
        self._clock = clock
        self._challenges_by: dict[str, Challenges] = {}  # each host's own open challenges
        self._first_run = first_run
        self._new_owner = uuid4()  # the id a passkey made before its owner exists is made for
        self._first_lock = asyncio.Lock()  # one first-run set-up at a time here; the database guards the rest
        # Refused first-run tries wait like failed sign-ins (5 in 10 minutes, then 1 minute), so a local
        # process cannot flood the audit log: at most 5 audited refusals before each minute's wait.
        self._first_wait = SignInWait(clock)

    @property
    def site(self) -> Site:
        """Where the request being handled came through (the host name a new passkey is made for).

        This computer's own address (as this dashboard was started with) outside a request and for any
        request at localhost; the owner's site address for a request that came through it.
        """
        here = current_site()
        return self._site if here is None or is_local(here) else here

    @property
    def _challenges(self) -> Challenges:
        """The open challenges of the host this request came through."""
        rp_id = self.site.rp_id
        found = self._challenges_by.get(rp_id)
        if found is None:
            found = self._challenges_by[rp_id] = Challenges(self._clock)
        return found

    def _row(self, made: NewPasskey, now: datetime, name: str | None = None) -> PasskeyRow:
        """The row to keep for a new passkey, with the host name it was made at (ADR-042).

        It is added by the person it belongs to (the store writes their id as ``created_by``).
        """
        row = PasskeyRow(made.credential_id, made.public_key, made.sign_count, "", now, rp_id=self.site.rp_id)
        return row if name is None else replace(row, name=name)

    async def _any(self) -> bool:
        return await self._rows.active() is not None

    async def own_known(self, user_id: UUID, *, leave_out: bytes | None = None) -> list[KnownPasskey]:
        """``user_id``'s own active passkeys made for this host (``leave_out``: one not to offer)."""
        return [
            _known(row)
            for row in await self._rows.of_user(user_id)
            if row.rp_id == self.site.rp_id and row.credential_id != leave_out
        ]

    async def _signed(self, key: str, answer: dict[str, object], now: datetime) -> PasskeyRow:
        """Check a signed answer for the open challenge ``key``; the stored passkey that signed it.

        The passkey is found by the credential id the answer names, among the tenant's active passkeys,
        and must have been made for this host. Raises :class:`PasskeyError` when it does not hold.
        Sign-in keeps several challenges open at once, so the one this answer signed is the one taken.
        """
        if key == SIGN_IN:
            challenge = self._challenges.take_many(SIGN_IN, challenge_of(answer))
        else:
            challenge = self._challenges.take(key)
        credential_id = credential_id_of(answer)
        row = None if credential_id is None else await self._rows.by_credential(credential_id)
        if row is None:
            raise PasskeyError("passkey.unknown")
        site = self.site
        if row.rp_id != site.rp_id:
            raise PasskeyError(OTHER_HOST)
        used, count = verify_approval(site, challenge, answer, [_known(row)])
        if not await self._rows.record_use(used.credential_id, count, now):
            raise PasskeyError("passkey.counter_went_back")
        return row

    async def _checked(self, key: str, answer: dict[str, object], now: datetime) -> UUID | None:
        """Who signed the answer for the open challenge ``key`` (the passkey's user)."""
        return (await self._signed(key, answer, now)).user_id

    async def principal(self, user_id: UUID) -> Principal | None:
        """The person ``user_id`` with their role now, or None (disabled, unknown, no tenant role)."""
        return await principal_of(self._db, self._tenant, user_id)

    async def status(self) -> tuple[bool, bool]:
        """(a passkey exists, set-up or recovery is open on this run)."""
        overview = await self.overview()
        return overview.enrolled, overview.enrolment_open

    async def overview(self) -> PasskeyOverview:
        """Whether a passkey exists and when the newest was set up, and which set-up is open now."""
        row = await self._rows.active()
        return PasskeyOverview(
            enrolled=row is not None,
            enrolment_open=self._code is not None and self._wrong_here() < MAX_WRONG_CODES,
            first_run_open=self._first_run and row is None and is_local(self.site),
            set_up_at=None if row is None else row.created_at,
            keeps_others=self._keep_others,
        )

    def _wrong_here(self) -> int:
        """Wrong start-up codes typed at the host this request came through (each host counts its own)."""
        return self._wrong.get(self.site.rp_id, 0)

    def _check_code(self, code: str) -> None:
        if self._code is None or self._wrong_here() >= MAX_WRONG_CODES:
            raise PasskeyError("passkey.enrol_closed")
        if not hmac.compare_digest(code.encode(), self._code.encode()):
            self._wrong[self.site.rp_id] = self._wrong_here() + 1
            raise PasskeyError("passkey.wrong_code")

    async def _for_whom(self) -> PasskeyUser:
        """Who a passkey made with the code is for: the owner recovered, or the owner a first one makes."""
        owners = await self._users.owners()
        if self._recover_user is not None:
            found = next((u for u in owners if u.user_id == self._recover_user), None)
            if found is None:
                raise PasskeyError(NOT_AN_OWNER)
            return PasskeyUser.of(found.user_id, found.display_name)
        if owners:
            return PasskeyUser.of(owners[0].user_id, owners[0].display_name)
        return PasskeyUser.of(self._new_owner, NEW_OWNER_NAME)

    async def enrol_options(self, code: str) -> dict[str, object]:
        """Options to make a passkey, if set-up is open and ``code`` is the one printed at start.

        No passkey is excluded: recovering on the same device must work.
        """
        self._check_code(code)
        if not is_local(self.site) and not await self._any():
            raise PasskeyError(FIRST_AT_LOCALHOST)
        user = await self._for_whom()
        return enrol_options(self.site, self._challenges.issue(ENROL), [], user)

    def _recovered(self, now: datetime) -> Callable[[UUID, int], Callable[[AuditRow | None], AuditRow]]:
        """The ``identity.recovered`` entry, once the store knows whose passkey it is and what it revoked."""

        def draft(owner: UUID, revoked: int) -> Callable[[AuditRow | None], AuditRow]:
            return self._ledger.chained(
                AuditDraft(
                    at=now,
                    actor=IDENTITY,
                    action=RECOVERED,
                    outcome=AuditOutcome.INFO,
                    reason_code="identity.start_up_code",
                    correlation_id=uuid4(),
                    target_ref=f"user:{owner}",
                    details={"revoked": revoked, "kept_others": self._keep_others},
                )
            )

        return draft

    async def enrol(self, code: str, answer: dict[str, object]) -> UUID:
        """Keep the new passkey: the first one, or an owner's recovery; audited either way.

        Returns whose passkey it now is (an owner), so a session can start for them.
        """
        now = self._clock()
        recovering = False
        try:
            self._check_code(code)
            made = verify_enrol(self.site, self._challenges.take(ENROL), answer)
            row = self._row(made, now)
            recovering = await self._any()
            if not recovering and not is_local(self.site):
                raise PasskeyError(FIRST_AT_LOCALHOST)
            owner = await (self._recover(row, now) if recovering else self._first(row))
        except PasskeyError as exc:
            await self._audit("passkey.enrol", exc.code, now, allowed=False)
            raise
        self._code = None  # one set-up per printed code
        if recovering:
            say(get_logger("agentzaaheen.passkey"), "identity_recovered", actor=f"user:{owner}")
        verdict = "passkey.enrolled"
        if recovering:
            verdict = "passkey.added" if self._keep_others else "passkey.replaced"
        await self._audit("passkey.enrol", verdict, now, allowed=True, by=owner)
        return owner

    async def _first(self, row: PasskeyRow) -> UUID:
        if not await self._rows.add_first(row, self._new_owner):
            raise PasskeyError("passkey.not_saved")
        saved = await self._rows.by_credential(row.credential_id)
        if saved is None or saved.user_id is None:  # pragma: no cover  # saved with its owner just above
            raise PasskeyError("passkey.not_saved")
        return saved.user_id

    async def _recover(self, row: PasskeyRow, now: datetime) -> UUID:
        done = await self._rows.recover(
            row, self._recover_user, revoke_others=not self._keep_others, audit=self._recovered(now)
        )
        if done is None:  # the very same credential again, or the owner named is no longer an owner
            raise PasskeyError("passkey.not_saved")
        return done.user_id

    async def first_run_options(self) -> dict[str, object]:
        """Options to make the first passkey with no code: only while none exists (ADR-SEC-015)."""
        now = self._clock()
        if self._first_wait.waiting():
            raise PasskeyError(FIRST_RUN_WAIT)
        if not self._first_run or not is_local(self.site) or await self._any():
            await self._first_refused(FIRST_RUN_CLOSED, now)
            raise PasskeyError(FIRST_RUN_CLOSED)
        user = await self._for_whom()
        return enrol_options(self.site, self._challenges.issue(FIRST_RUN), [], user)

    async def _first_refused(self, reason: str, now: datetime) -> None:
        """Audit one refused first-run try and count it; enough of them start a minute's wait."""
        await self._audit("passkey.first_run", reason, now, allowed=False)
        if self._first_wait.failed():
            say(get_logger("agentzaaheen.passkey"), "passkey_first_run_waiting")

    async def first_run(self, answer: dict[str, object]) -> UUID:
        """Keep the first passkey made with no code; refused once any passkey exists. Audited either way.

        It only ever *adds* the first passkey, never replaces one: if two set-ups race, the store lets
        exactly one in (checked under the identity lock) and the other is refused as closed. Returns the
        owner it made (whose passkey it is), so a session can start for them.
        """
        async with self._first_lock:
            now = self._clock()
            if self._first_wait.waiting():  # not audited: the wait is what keeps the audit log readable
                raise PasskeyError(FIRST_RUN_WAIT)
            try:
                if not self._first_run or not is_local(self.site) or await self._any():
                    raise PasskeyError(FIRST_RUN_CLOSED)
                made = verify_enrol(self.site, self._challenges.take(FIRST_RUN), answer)
                owner = await self._first(self._row(made, now))
            except PasskeyError as exc:
                code = FIRST_RUN_CLOSED if exc.code == "passkey.not_saved" else exc.code
                await self._first_refused(code, now)
                raise PasskeyError(code) from None
            self._first_wait.succeeded()
            say(get_logger("agentzaaheen.passkey"), "passkey_first_run_set_up")
            await self._audit("passkey.first_run", "passkey.enrolled_first_run", now, allowed=True, by=owner)
            return owner

    # ---- another passkey for a person (the checks around it are OwnPasskeys')

    def add_options(self, user: PasskeyUser, user_id: UUID, existing: list[bytes]) -> dict[str, object]:
        """Options to make another passkey for ``user_id``; ``existing`` (theirs) are not made again."""
        return enrol_options(self.site, self._challenges.issue(f"{ADD}:{user_id}"), existing, user)

    def made(self, user_id: UUID, answer: dict[str, object], now: datetime, name: str) -> PasskeyRow:
        """The checked new passkey for ``user_id``'s open add challenge, as a row to keep (not saved yet)."""
        made = verify_enrol(self.site, self._challenges.take(f"{ADD}:{user_id}"), answer)
        return self._row(made, now, name)

    # ---- approving and stepping up

    async def approve_options(self, request_id: UUID, by: Principal | None = None) -> dict[str, object]:
        """Options for Windows Hello to sign a challenge for this one request (``by``'s passkeys offered)."""
        verdict = await self._control.approvable(request_id)
        if verdict is not Verdict.DONE:
            raise PasskeyError(verdict.value)
        if not await self._any():
            raise PasskeyError(Verdict.NO_PASSKEY.value)
        known = [] if by is None or by.user_id is None else await self.own_known(by.user_id)
        return approve_options(self.site, self._challenges.issue(f"approve:{request_id}"), known)

    async def approve(self, request_id: UUID, answer: dict[str, object], *, by: Principal) -> Verdict:
        """Check the signed answer for this request; if ``by`` signed it, approve with it as the step-up."""
        now = self._clock()
        try:
            signer = await self._checked(f"approve:{request_id}", answer, now)
            if not by.signed_by(signer):
                raise PasskeyError(OTHER_USER)
        except PasskeyError as exc:
            await self._audit(
                "registry.approve", exc.code, now, allowed=False, request_id=request_id, by=by.user_id
            )
            return Verdict.PASSKEY_FAILED
        return await self._control.approve(
            request_id, principal=by, channel=Channel.DASHBOARD, step_up_at=now, now=now
        )

    async def step_up_options(
        self, purpose: str, by: Principal | None = None, *, leave_out: bytes | None = None
    ) -> dict[str, object]:
        """Options for Windows Hello to sign one exact change, named by ``purpose`` (``step:...``).

        With ``by``, only that person's own passkeys are offered (``leave_out``: one of them not to offer);
        without, the device offers its own.
        """
        if not purpose.startswith("step:"):
            raise PasskeyError("passkey.bad_purpose")
        if not await self._any():
            raise PasskeyError(Verdict.NO_PASSKEY.value)
        known = (
            [] if by is None or by.user_id is None else await self.own_known(by.user_id, leave_out=leave_out)
        )
        return approve_options(self.site, self._challenges.issue(purpose), known)

    async def signed_step_up(
        self, purpose: str, answer: dict[str, object], *, by: Principal
    ) -> SignedStepUp | None:
        """A good signature by ``by`` for exactly ``purpose``: when, and with which passkey; else None.

        Audited either way. A signature by anyone else is refused ``step_up.other_user``.
        """
        now = self._clock()
        try:
            row = await self._signed(purpose, answer, now)
            if not by.signed_by(row.user_id):
                raise PasskeyError(OTHER_USER)
        except PasskeyError as exc:
            await self._audit("passkey.step_up", exc.code, now, allowed=False, purpose=purpose, by=by.user_id)
            return None
        await self._audit(
            "passkey.step_up", "passkey.step_up_ok", now, allowed=True, purpose=purpose, by=row.user_id
        )
        return SignedStepUp(now, row.credential_id)

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        """The time of a good signature by ``by`` for exactly ``purpose``, or ``None`` (audited) if not.

        A signature by anyone else is refused ``step_up.other_user``: each person approves with their own.
        """
        signed = await self.signed_step_up(purpose, answer, by=by)
        return None if signed is None else signed.at

    # ---- signing in

    async def sign_in_options(self) -> dict[str, object]:
        """Options for Windows Hello to sign in (ADR-SEC-010): no list, the device offers its own passkeys."""
        if not await self._any():
            raise PasskeyError(Verdict.NO_PASSKEY.value)
        return approve_options(self.site, self._challenges.issue_many(SIGN_IN), [])

    async def sign_in(self, answer: dict[str, object]) -> UUID | None:
        """Who signed the open sign-in challenge (the passkey's user), or None; audited either way."""
        now = self._clock()
        try:
            signer = await self._checked(SIGN_IN, answer, now)
            if signer is None:  # pragma: no cover  # every passkey names its user since migration 0035
                raise PasskeyError("passkey.unknown")
        except PasskeyError as exc:
            await self._audit("session.sign_in", exc.code, now, allowed=False)
            return None
        await self._audit("session.sign_in", "session.signed_in", now, allowed=True, by=signer)
        return signer

    async def signed_out(self, reason: str, user_id: UUID | None = None) -> None:
        """Audit a session's end: ``reason`` is a fixed code (``session.by_button``, ``session.idle`` ...)."""
        await self._audit("session.sign_out", reason, self._clock(), allowed=True, by=user_id)

    async def _audit(  # noqa: PLR0913  # what, why, when, the outcome, what it was for, and who
        self,
        action: str,
        reason: str,
        now: datetime,
        *,
        allowed: bool,
        request_id: UUID | None = None,
        purpose: str | None = None,
        by: UUID | None = None,
    ) -> None:
        say(get_logger("agentzaaheen.passkey"), "passkey_decided", action=action, verdict=reason)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=_actor(by),
                action=action,
                outcome=AuditOutcome.ALLOW if allowed else AuditOutcome.DENY,
                reason_code=reason,
                correlation_id=uuid4(),
                target_ref=purpose if request_id is None else f"request:{request_id}",
                details={} if request_id is None else {"request": str(request_id)},
            )
        )
