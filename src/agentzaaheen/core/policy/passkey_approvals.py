"""Setting up the owner's passkey, and approving registry requests with it (ADR-SEC-007).

Set-up works only while the dashboard was started with a one-time code (it
must be sent back); five wrong codes close it until the next start. If a
passkey already exists, set-up *replaces* it (the old one is revoked and
stops working): that is how a lost passkey is recovered, by someone at this
laptop's terminal (Chairman, 20 Oct 2026). On a fresh install, where no
passkey exists yet, the laptop dashboard may also set up the *first* one with
no code (ADR-SEC-015): only while none is active, only from its own page, and
the database's one-active index makes sure two tries at once cannot both win;
it never replaces a passkey, so recovery still needs the code. Approving: a
challenge is issued for one request only, the browser has Windows Hello sign
it, and the signed answer is checked here with the stored public key. Only
then is ``RegistryControl.approve`` called, with the time of that check as the
step-up. Signing in to the dashboard is the
same check for the purpose ``signin`` (ADR-SEC-010). Every set-up, approval,
sign-in, sign-out and failed check is audited (never the credential, the
signature, the challenge or a session token).

Each check knows **who signed**: the user the passkey belongs to (ADR-042).
Signing in says who is signed in; a step-up or an approval counts only when
the person who signed is the one acting (:class:`Principal`), else it is
refused ``step_up.other_user``. Audit entries name that person ``user:<uuid>``;
a check that failed before anyone was known names ``system:passkey``.
"""

from __future__ import annotations

import asyncio
import hmac
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from agentzaaheen.core.auth import (
    FIRST_RUN,
    SIGN_IN,
    Challenges,
    KnownPasskey,
    NewPasskey,
    PasskeyError,
    SignInWait,
    Site,
    approve_options,
    enrol_options,
    verify_approval,
    verify_enrol,
)
from agentzaaheen.core.policy.access import Channel
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import OTHER_USER, Principal, principal_of
from agentzaaheen.core.policy.registry_control import RegistryControl, Verdict
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, PasskeyRow, PasskeyRows

MAX_WRONG_CODES = 5
NOBODY = "system:passkey"  # the audit actor when a check failed before anyone was known
ENROL = "enrol"
FIRST_RUN_CLOSED = "passkey.first_run_closed"
FIRST_RUN_WAIT = "passkey.first_run_wait"


@dataclass(frozen=True)
class PasskeyOverview:
    """How the passkey stands: whether one exists (and since when), and which set-up is open now."""

    enrolled: bool
    enrolment_open: bool  # set-up or replacement with the start-up code
    first_run_open: bool  # the first passkey, with no code (none exists yet, ADR-SEC-015)
    set_up_at: datetime | None


def _actor(user_id: UUID | None) -> str:
    return NOBODY if user_id is None else f"user:{user_id}"


class PasskeyApprovals:
    """One tenant's passkey: set it up once, then use it for each approval, as the person who signs."""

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
    ) -> None:
        """``first_run``: the first passkey may be set up with no code while none exists (laptop only)."""
        self._db = db
        self._rows = PasskeyRows(db.scoped(tenant_id))
        self._ledger = Ledger(db, tenant_id)
        self._tenant = tenant_id
        self._control = control
        self._site = site
        self._code = enrol_code
        self._wrong = 0
        self._clock = clock
        self._challenges = Challenges(clock)
        self._first_run = first_run
        self._first_lock = asyncio.Lock()  # one first-run set-up at a time here; the database guards the rest
        # Refused first-run tries wait like failed sign-ins (5 in 10 minutes, then 1 minute), so a local
        # process cannot flood the audit log: at most 5 audited refusals before each minute's wait.
        self._first_wait = SignInWait(clock)

    def _row(self, made: NewPasskey, now: datetime) -> PasskeyRow:
        """The row to keep for a new passkey, with the host name it was made at (ADR-042).

        It is added by the person it belongs to (the store writes their id as ``created_by``).
        """
        return PasskeyRow(
            made.credential_id, made.public_key, made.sign_count, "", now, rp_id=self._site.rp_id
        )

    async def _known(self) -> list[KnownPasskey]:
        row = await self._rows.active()
        return [] if row is None else [KnownPasskey(row.credential_id, row.public_key, row.sign_count)]

    async def _owner_of_active(self) -> UUID | None:
        row = await self._rows.active()
        return None if row is None else row.user_id

    async def _checked(self, key: str, answer: dict[str, object], now: datetime) -> UUID | None:
        """Check a signed answer for the open challenge ``key``; who signed (the passkey's user).

        Raises :class:`PasskeyError` when it does not hold.
        """
        challenge = self._challenges.take(key)
        row = await self._rows.active()
        if row is None:
            raise PasskeyError("passkey.unknown")
        known = [KnownPasskey(row.credential_id, row.public_key, row.sign_count)]
        used, count = verify_approval(self._site, challenge, answer, known)
        if not await self._rows.record_use(used.credential_id, count, now):
            raise PasskeyError("passkey.counter_went_back")
        return row.user_id

    async def principal(self, user_id: UUID) -> Principal | None:
        """The person ``user_id`` with their role now, or None (disabled, unknown, no tenant role)."""
        return await principal_of(self._db, self._tenant, user_id)

    async def status(self) -> tuple[bool, bool]:
        """(a passkey exists, set-up or replacement is open on this run)."""
        overview = await self.overview()
        return overview.enrolled, overview.enrolment_open

    async def overview(self) -> PasskeyOverview:
        """Whether a passkey exists and when it was set up, and which set-up is open now."""
        row = await self._rows.active()
        return PasskeyOverview(
            enrolled=row is not None,
            enrolment_open=self._code is not None and self._wrong < MAX_WRONG_CODES,
            first_run_open=self._first_run and row is None,
            set_up_at=None if row is None else row.created_at,
        )

    def _check_code(self, code: str) -> None:
        if self._code is None or self._wrong >= MAX_WRONG_CODES:
            raise PasskeyError("passkey.enrol_closed")
        if not hmac.compare_digest(code.encode(), self._code.encode()):
            self._wrong += 1
            raise PasskeyError("passkey.wrong_code")

    async def enrol_options(self, code: str) -> dict[str, object]:
        """Options to make the passkey, if set-up is open and ``code`` is the one printed at start.

        The current passkey is not excluded: replacing it on the same laptop must work.
        """
        self._check_code(code)
        return enrol_options(self._site, self._challenges.issue(ENROL), [])

    async def enrol(self, code: str, answer: dict[str, object]) -> UUID:
        """Check the new passkey and keep its public half, replacing any old one; audited either way.

        Returns whose passkey it now is (the owner), so a session can start for them.
        """
        now = self._clock()
        replacing = False
        try:
            self._check_code(code)
            made = verify_enrol(self._site, self._challenges.take(ENROL), answer)
            row = self._row(made, now)
            replacing = await self._rows.active() is not None
            done = await (self._rows.replace if replacing else self._rows.add_first)(row)
            owner = await self._owner_of_active() if done else None
            if owner is None:
                raise PasskeyError("passkey.not_saved")
        except PasskeyError as exc:
            await self._audit("passkey.enrol", exc.code, now, allowed=False)
            raise
        self._code = None  # one set-up per printed code
        await self._audit(
            "passkey.enrol",
            "passkey.replaced" if replacing else "passkey.enrolled",
            now,
            allowed=True,
            by=owner,
        )
        return owner

    async def first_run_options(self) -> dict[str, object]:
        """Options to make the first passkey with no code: only while none exists (ADR-SEC-015)."""
        now = self._clock()
        if self._first_wait.waiting():
            raise PasskeyError(FIRST_RUN_WAIT)
        if not self._first_run or await self._rows.active() is not None:
            await self._first_refused(FIRST_RUN_CLOSED, now)
            raise PasskeyError(FIRST_RUN_CLOSED)
        return enrol_options(self._site, self._challenges.issue(FIRST_RUN), [])

    async def _first_refused(self, reason: str, now: datetime) -> None:
        """Audit one refused first-run try and count it; enough of them start a minute's wait."""
        await self._audit("passkey.first_run", reason, now, allowed=False)
        if self._first_wait.failed():
            say(get_logger("agentzaaheen.passkey"), "passkey_first_run_waiting")

    async def first_run(self, answer: dict[str, object]) -> UUID:
        """Keep the first passkey made with no code; refused once any passkey exists. Audited either way.

        It only ever *adds* the first passkey, never replaces one: if two set-ups race, the database's
        one-active index lets exactly one in and the other is refused as closed. Returns the owner it
        made (whose passkey it is), so a session can start for them.
        """
        async with self._first_lock:
            now = self._clock()
            if self._first_wait.waiting():  # not audited: the wait is what keeps the audit log readable
                raise PasskeyError(FIRST_RUN_WAIT)
            try:
                if not self._first_run or await self._rows.active() is not None:
                    raise PasskeyError(FIRST_RUN_CLOSED)
                made = verify_enrol(self._site, self._challenges.take(FIRST_RUN), answer)
                if not await self._rows.add_first(self._row(made, now)):  # another set-up got there first
                    raise PasskeyError(FIRST_RUN_CLOSED)
                owner = await self._owner_of_active()
                if owner is None:  # pragma: no cover  # the row was saved with its owner just above
                    raise PasskeyError(FIRST_RUN_CLOSED)
            except PasskeyError as exc:
                await self._first_refused(exc.code, now)
                raise
            self._first_wait.succeeded()
            say(get_logger("agentzaaheen.passkey"), "passkey_first_run_set_up")
            await self._audit("passkey.first_run", "passkey.enrolled_first_run", now, allowed=True, by=owner)
            return owner

    async def approve_options(self, request_id: UUID) -> dict[str, object]:
        """Options for Windows Hello to sign a challenge for this one request."""
        verdict = await self._control.approvable(request_id)
        if verdict is not Verdict.DONE:
            raise PasskeyError(verdict.value)
        known = await self._known()
        if not known:
            raise PasskeyError(Verdict.NO_PASSKEY.value)
        return approve_options(self._site, self._challenges.issue(f"approve:{request_id}"), known)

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

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        """Options for Windows Hello to sign one exact change, named by ``purpose`` (``step:...``)."""
        if not purpose.startswith("step:"):
            raise PasskeyError("passkey.bad_purpose")
        known = await self._known()
        if not known:
            raise PasskeyError(Verdict.NO_PASSKEY.value)
        return approve_options(self._site, self._challenges.issue(purpose), known)

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        """The time of a good signature by ``by`` for exactly ``purpose``, or ``None`` (audited) if not.

        A signature by anyone else is refused ``step_up.other_user``: each person approves with their own.
        """
        now = self._clock()
        try:
            signer = await self._checked(purpose, answer, now)
            if not by.signed_by(signer):
                raise PasskeyError(OTHER_USER)
        except PasskeyError as exc:
            await self._audit("passkey.step_up", exc.code, now, allowed=False, purpose=purpose, by=by.user_id)
            return None
        await self._audit(
            "passkey.step_up", "passkey.step_up_ok", now, allowed=True, purpose=purpose, by=signer
        )
        return now

    async def sign_in_options(self) -> dict[str, object]:
        """Options for Windows Hello to sign in to the dashboard (ADR-SEC-010)."""
        known = await self._known()
        if not known:
            raise PasskeyError(Verdict.NO_PASSKEY.value)
        return approve_options(self._site, self._challenges.issue(SIGN_IN), known)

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
