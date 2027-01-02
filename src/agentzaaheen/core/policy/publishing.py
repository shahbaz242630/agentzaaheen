"""Publishing one accepted result as one GitHub pull request with one new file (ADR-SEC-024, F23).

A person's action, never an agent's tool: no model holds it, the Board's operations do not name it, and it is
asked only from the dashboard. It never merges. :meth:`Publishing.publish`, in order, the first failure being
the answer (audited, in plain words, nothing sent):

1. **Who.** An owner or admin of that workspace (:data:`Operation.PUBLISH_RESULT`).
2. **What.** Only :attr:`~agentzaaheen.core.policy.chain_results.ChainResult.final`. Never a result that may
   hold customer words (a run on the customer side, or an answer tagged as customer data).
3. **The brakes.** Standby, STOP ALL, the workspace's freeze, the publisher switched off on Customize. Asked
   again just before the first write and between the writes, together with whether the publisher is still the
   one the file was made for (disconnected, or given another key or folder: it stops there).
4. **Once, and not too often.** One live publication per result; :data:`DAILY_CAP` a day per workspace.
5. **The file**, built by code (:mod:`~agentzaaheen.core.policy.publish_file`): refused, never rewritten.
   Before that, what only an editor needs is left out (source numbers, the list of claims, our own notes:
   :mod:`~agentzaaheen.core.policy.clean_draft`), and the page says so. What is shown and signed is that file.
6. **The leak check** with today's customer names, on the whole file; no list, or an empty one nobody
   confirmed, refuses, as for an email.
7. **GitHub, read fresh:** the repository, whether it is public, its default branch, nothing yet at that path.
8. **The same bytes.** What is signed is :attr:`~agentzaaheen.core.sdk.publish.FilePlan.digest`: the result,
   repository, public or not, base branch, path and the file's SHA-256. Everything above is worked out again
   at each step, and a digest that differs from the one the person was shown is refused.
9. **The passkey** of that person on exactly that digest.
10. **At most once.** One transaction writes the row ``approved`` then ``sending`` with its audit entry; only
    then a branch, a file and a pull request are made, one attempt each. A clear refusal ends it ``failed``;
    no clear answer ends it ``maybe``.

A ``maybe`` is settled by :meth:`Publishing.settle`, which only looks for our own branch and its pull request
(:meth:`PublishHost.trace`); nothing is ever sent again. When GitHub can no longer tell (the repository was
renamed or deleted), a person who looked there closes it with their passkey (:meth:`Publishing.close`). A
send that wakes up after its row ended writes nothing more; a pull request that was opened all the same is
audited (``publish.opened_late``) and told to the person. A branch left behind by a failure stays at GitHub:
the publisher holds no call that deletes.

A result made from outside text, or where that is not known, is not refused: the page says so first.

Audit entries (``publish.*``) and log lines carry ids, hashes and codes: never a title, a path or a word.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import NameSource
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.chain_results import ChainResult
from agentzaaheen.core.policy.clean_draft import clean
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger, load_kill_switches
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.policy.publish_file import Refusal, build_file
from agentzaaheen.core.policy.publisher import PublishHost, key_slot, publisher_says
from agentzaaheen.core.policy.reply_names import NoNamesConfirmed, reply_names
from agentzaaheen.core.runner.leak import leak_check
from agentzaaheen.core.sdk import DataClass, SourceError, get_logger, say
from agentzaaheen.core.sdk.publish import (
    DAILY_CAP,
    FilePlan,
    Protection,
    RepoFacts,
    Step,
    branch_name,
    close_purpose,
    commit_message,
    is_digest,
    publish_purpose,
    pull_body,
    pull_title,
    pull_url,
)
from agentzaaheen.core.store import Database, SlotKey
from agentzaaheen.core.store.publications import (
    NewPublication,
    PublicationRow,
    Publications,
    PublisherRow,
    Publishers,
)

PUBLISHER = "system:publisher"  # the actor of a settlement
SETTLE_AFTER = timedelta(minutes=3)  # longer than the three writes can take together
LEFT_BEHIND = timedelta(minutes=10)  # one still "sending" this long after it began was cut off by a stop
CLOSE_AFTER = timedelta(minutes=10)  # one not clear for this long may be closed by a person


class PublishCode(StrEnum):
    """Why a result was not published, or how it ended. Safe to log, audit and show."""

    NOT_ALLOWED = "publish.not_allowed"
    UNKNOWN = "publish.unknown_result"
    NOT_ACCEPTED = "publish.not_accepted"
    CUSTOMER_WORDS = "publish.customer_words"
    STOP_ALL = "publish.stop_all"
    WORKSPACE_FROZEN = "publish.workspace_frozen"
    SWITCHED_OFF = "publish.switched_off"
    STANDBY = "publish.standby"
    NOT_CONNECTED = "publish.not_connected"
    ALREADY = "publish.already_published"
    DAILY_CAP = "publish.daily_cap"
    NAMES_OFF = "publish.names_check_off"
    LEAK = "publish.leak_check_failed"
    PATH_TAKEN = "publish.path_taken"
    CHANGED = "publish.changed"
    NEEDS_PASSKEY = "publish.needs_passkey"
    PASSKEY_FAILED = "publish.passkey_failed"
    NO_VAULT = "publish.no_vault"
    UNREACHABLE = "publish.unreachable"
    # How a publication ended
    OPENED = "publish.opened"
    NOT_SENT = "publish.not_sent"
    KEY_REFUSED = "publish.key_refused"
    BRANCH_REFUSED = "publish.branch_refused"
    FILE_REFUSED = "publish.file_refused"
    PULL_REFUSED = "publish.pull_refused"
    STOPPED = "publish.stopped"
    STOPPED_HALFWAY = "publish.stopped_halfway"
    NO_ANSWER = "publish.no_answer"
    # How a maybe was settled
    FOUND = "publish.found"
    BRANCH_ONLY = "publish.branch_only"
    NOT_FOUND = "publish.not_found"
    CLOSED = "publish.closed_by_a_person"
    # Closing one that cannot be settled
    NOT_OPEN = "publish.not_waiting"
    TOO_SOON = "publish.too_soon_to_close"
    CLOSE_FAILED = "publish.close_not_signed"
    CLOSE_UNCLEAR = "publish.close_not_clear"
    # The pull request was opened after its row had ended (a send that woke up late)
    OPENED_LATE = "publish.opened_late"


_NOTHING = "Nothing was published."
_LEFT = "A branch starting agentzaaheen/publish- was left in the repository; you can delete it on GitHub."
SAYS: dict[PublishCode, str] = {
    PublishCode.NOT_ALLOWED: "Only an owner or admin of this project, signed in on the dashboard, can "
    "publish.",
    PublishCode.UNKNOWN: "That result is not in this project.",
    PublishCode.NOT_ACCEPTED: "Only an accepted result can be published. Accept it first.",
    PublishCode.CUSTOMER_WORDS: "This result may hold customer data, so it can never be published.",
    PublishCode.STOP_ALL: "STOP ALL is on, so nothing is published until it is switched off.",
    PublishCode.WORKSPACE_FROZEN: "This project is frozen, so nothing is published from it until it is "
    "unfrozen.",
    PublishCode.SWITCHED_OFF: "GitHub publishing is switched off under Customize, Connectors.",
    PublishCode.STANDBY: "This copy is in standby, so it publishes nothing until the owner presses Go live.",
    PublishCode.NOT_CONNECTED: "GitHub publishing is not connected for this project (or it was changed "
    "just now). The owner sets it up under Customize, Project connections.",
    PublishCode.ALREADY: "This result was already published, or is being published now.",
    PublishCode.DAILY_CAP: f"This project has published {DAILY_CAP} times in the last day, the most "
    "allowed. Try again later; nothing was queued.",
    PublishCode.NAMES_OFF: "The customer-name check has no list to check with, so nothing may be "
    "published: the text could name a customer. Add your customers' names under Customize, Customer names, "
    "or have the owner confirm there that you have none.",
    PublishCode.LEAK: "The leak check failed: the text may hold a customer's name or details, an email "
    "address, a phone number or a secret. Ask for the text again without it.",
    PublishCode.PATH_TAKEN: "The repository already has a file with today's date and this title. "
    "Publishing never changes an existing file.",
    PublishCode.CHANGED: "Something changed since you looked (the text, the date, the folder, the "
    f"repository or whether it is public). {_NOTHING} Look at it again.",
    PublishCode.NEEDS_PASSKEY: "Confirm with your passkey to publish exactly this file.",
    PublishCode.PASSKEY_FAILED: f"Your passkey did not confirm this exact file. {_NOTHING}",
    PublishCode.NO_VAULT: "It cannot publish right now: the vault or passkeys are not set up here.",
    PublishCode.UNREACHABLE: f"GitHub could not be reached. {_NOTHING} Try again in a few minutes.",
    PublishCode.OPENED: "The pull request is open. Read it on GitHub, and merge it there when you are "
    "happy with it.",
    PublishCode.NOT_SENT: f"GitHub could not be reached. {_NOTHING} Try again later.",
    PublishCode.KEY_REFUSED: f"GitHub refused the key, or asked us to slow down. {_NOTHING} If it happens "
    "again, the owner connects GitHub publishing with a new key.",
    PublishCode.BRANCH_REFUSED: f"GitHub refused to make a new branch. {_NOTHING} A rule of the repository "
    "may limit new branches.",
    PublishCode.FILE_REFUSED: f"GitHub refused the new file, so no pull request was opened. {_LEFT}",
    PublishCode.PULL_REFUSED: f"GitHub refused the pull request. {_LEFT}",
    PublishCode.STOPPED: f"It was stopped before anything was sent. {_NOTHING}",
    PublishCode.STOPPED_HALFWAY: f"It was stopped halfway, so no pull request was opened. {_LEFT}",
    PublishCode.NO_ANSWER: "GitHub gave no clear answer, so the pull request may or may not be open. Agent "
    "Zaaheen looks for it within minutes and says here what it found; it never sends it twice.",
    PublishCode.FOUND: "The pull request is open: it was found on GitHub. Read it there, and merge it when "
    "you are happy with it.",
    PublishCode.BRANCH_ONLY: f"No pull request was opened. {_LEFT} You can publish the result again.",
    PublishCode.CLOSED: "Closed by a person who looked on GitHub. If a pull request does turn up there, "
    "close it or merge it on GitHub. You can publish the result again.",
    PublishCode.NOT_OPEN: "This one is already settled, or is not in this project. Nothing was changed.",
    PublishCode.TOO_SOON: f"Wait until it has been unclear for {CLOSE_AFTER.seconds // 60} minutes: it may "
    "still become clear by itself.",
    PublishCode.CLOSE_UNCLEAR: "Not closed: GitHub did not clearly say that the repository is gone, renamed "
    "or archived, so this one may still become clear by itself. Try later. If the key no longer works, the "
    "owner or an admin disconnects GitHub publishing first.",
    PublishCode.OPENED_LATE: "A pull request was opened on GitHub, but only after this publication had "
    "already ended here. Look at it on GitHub: close it there if you do not want it, or if "
    "there is a second one.",
    PublishCode.CLOSE_FAILED: "Your passkey did not confirm closing this one. Nothing was changed.",
    PublishCode.NOT_FOUND: "It never reached GitHub: no branch and no pull request were found. You can "
    "publish the result again.",
}


def _says(code: str) -> str:
    """How a publication ended, in plain words (a row holds only this module's own codes)."""
    try:
        return SAYS[PublishCode(code)]
    except ValueError:
        return "It ended in a way this version does not know."


@dataclass(frozen=True)
class NotNow:
    """Why a result cannot be published now: a code and its plain words."""

    code: str
    says: str


def _not_now(code: PublishCode) -> NotNow:
    return NotNow(code.value, SAYS[code])


@dataclass(frozen=True)
class Preview:
    """Exactly what would be published, for a person to read before they sign it."""

    plan: FilePlan
    title: str
    links: tuple[str, ...]
    names: tuple[str, ...]  # bare names some sites turn into links; not a complete list
    outside_text: bool  # made from outside text, or not known: the page says so plainly
    protection: Protection
    left_out: tuple[str, ...] = ()  # what of the accepted result is not in the file, in plain words
    still_in: tuple[str, ...] = ()  # source numbers still in the file, each with the words around it


@dataclass(frozen=True)
class PublishOutcome:
    """How one approval ended, in plain words, with the pull request's address once there is one."""

    code: str
    says: str
    pull_url: str | None = None


@dataclass(frozen=True)
class PublicationView:
    """One publication as the page shows it: where it went and how it stands; never the text."""

    publication_id: UUID
    review_id: UUID
    state: str
    code: str | None
    says: str
    repo: str
    public: bool
    path: str
    pull_url: str | None
    approved_at: datetime
    finished_at: datetime | None
    branch: str  # our own branch: what a person looks for on GitHub
    may_close: bool  # not clear for long enough that a person may close it


@dataclass(frozen=True)
class _Ready:
    """Everything a publication needs, worked out fresh."""

    plan: FilePlan
    title: str
    links: tuple[str, ...]
    names: tuple[str, ...]
    outside_text: bool
    publisher: PublisherRow
    facts: RepoFacts
    token: SecretStr = field(repr=False)
    left_out: tuple[str, ...]
    still_in: tuple[str, ...] = field(repr=False)


class Results(Protocol):
    """One chain result, read fresh (``ChainResults`` in real use)."""

    async def one(self, workspace_id: UUID, review_id: UUID) -> ChainResult | None:
        """The result, or None if it is not in that workspace."""
        ...


type KeyOpener = Callable[[SlotKey], Awaitable[SecretStr | None]]


class Publishing:
    """One tenant's publishing: show a result as it would be, publish it once, settle what is not clear."""

    def __init__(  # noqa: PLR0913  # the store, whose, and each part handed in
        self,
        db: Database,
        tenant_id: UUID,
        *,
        host: PublishHost,
        results: Results,
        passkeys: StepUp | None,
        names: NameSource | None,
        no_names: NoNamesConfirmed | None,
        opener: KeyOpener,
        switched_on: Callable[[], Awaitable[bool]],
        standby: Callable[[], bool],
        clock: Callable[[], datetime],
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._host = host
        self._results = results
        self._passkeys = passkeys
        self._names = names
        self._no_names = no_names
        self._opener = opener
        self._switched_on = switched_on
        self._standby = standby  # whether this copy is in standby now (ADR-047)
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.publishing")

    def _rows(self, workspace_id: UUID) -> Publications:
        return Publications(self._db.scoped(self._tenant, workspace_id))

    # ---- what the page shows

    def may_publish(self, principal: Principal) -> bool:
        """Whether this person may publish here, with their passkey."""
        return may_on_dashboard(principal.role, Operation.PUBLISH_RESULT, self._clock())

    async def listed(self, workspace_id: UUID) -> tuple[PublicationView, ...]:
        """The newest publications of the project."""
        now = self._clock()
        return tuple(_view(row, now) for row in await self._rows(workspace_id).recent())

    async def preview(self, workspace_id: UUID, review_id: UUID, principal: Principal) -> Preview | NotNow:
        """Exactly what publishing this result would add, and where; or why it cannot be published now."""
        now = self._clock()
        ready = await self._ready(workspace_id, review_id, principal, now)
        if isinstance(ready, NotNow):
            return ready
        facts = ready.facts
        protection = await self._host.protection(ready.token, facts.repo, facts.base)
        await Publishers(self._db.scoped(self._tenant, workspace_id)).seen(
            facts.repo, base=facts.base, public=facts.public, protection=protection, at=now
        )
        return Preview(
            ready.plan,
            ready.title,
            ready.links,
            ready.names,
            ready.outside_text,
            protection,
            ready.left_out,
            ready.still_in,
        )

    # ---- approve and publish

    async def options(
        self, workspace_id: UUID, review_id: UUID, digest: str, principal: Principal
    ) -> dict[str, object] | NotNow:
        """Passkey options that sign exactly the file the person was shown, if it may be published now."""
        ready = await self._ready(workspace_id, review_id, principal, self._clock(), digest)
        if isinstance(ready, NotNow):
            return ready
        if self._passkeys is None:
            return _not_now(PublishCode.NO_VAULT)
        try:
            return await self._passkeys.step_up_options(publish_purpose(workspace_id, ready.plan))
        except PasskeyError:
            return _not_now(PublishCode.NO_VAULT)

    async def publish(  # one return per rule
        self,
        workspace_id: UUID,
        review_id: UUID,
        digest: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> PublishOutcome:
        """Publish exactly the file the person was shown and signed, once, after every rule again."""
        now = self._clock()
        ready = await self._ready(workspace_id, review_id, principal, now, digest)
        if isinstance(ready, NotNow):
            return await self._refused(workspace_id, review_id, ready, principal, now)
        if self._passkeys is None or principal.user_id is None:
            return await self._refused(
                workspace_id, review_id, _not_now(PublishCode.NO_VAULT), principal, now
            )
        if credential is None:
            return PublishOutcome(PublishCode.NEEDS_PASSKEY.value, SAYS[PublishCode.NEEDS_PASSKEY])
        purpose = publish_purpose(workspace_id, ready.plan)
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        if signed is None or not self._fresh(principal, signed):
            failed = _not_now(PublishCode.PASSKEY_FAILED)
            return await self._refused(workspace_id, review_id, failed, principal, now)
        stopped = await self._stopped(workspace_id)  # again: reading GitHub and signing took a while
        if stopped is not None:
            return await self._refused(workspace_id, review_id, _not_now(stopped), principal, now)
        return await self._approved_and_sent(workspace_id, ready, principal, principal.user_id, signed)

    def _fresh(
        self, principal: Principal, signed: datetime, operation: Operation = Operation.PUBLISH_RESULT
    ) -> bool:
        return authorize(
            principal.role,
            operation,
            Channel.DASHBOARD,
            step_up_at=signed,
            now=max(self._clock(), signed),
        ).allowed

    async def _ready(  # noqa: PLR0911, PLR0912  # one return per rule, in the module text's order
        self,
        workspace_id: UUID,
        review_id: UUID,
        principal: Principal,
        now: datetime,
        shown: str | None = None,
    ) -> _Ready | NotNow:
        """Every rule but the passkey, worked out fresh. ``shown``: the digest the person was shown."""
        if not self.may_publish(principal):
            return _not_now(PublishCode.NOT_ALLOWED)
        result = await self._results.one(workspace_id, review_id)
        if result is None:
            return _not_now(PublishCode.UNKNOWN)
        parts = result.final
        if parts is None:
            return _not_now(PublishCode.NOT_ACCEPTED)
        if result.tainted or any(f.data_class is DataClass.CUSTOMER_PII for f in result.answers):
            return _not_now(PublishCode.CUSTOMER_WORDS)
        stopped = await self._stopped(workspace_id)
        if stopped is not None:
            return _not_now(stopped)
        publisher = await Publishers(self._db.scoped(self._tenant, workspace_id)).get()
        if publisher is None or publisher.status != "live":
            return _not_now(PublishCode.NOT_CONNECTED)
        today, live = await self._rows(workspace_id).counts(review_id, now)
        if live:
            return _not_now(PublishCode.ALREADY)
        if today >= DAILY_CAP:
            return _not_now(PublishCode.DAILY_CAP)
        draft = await asyncio.to_thread(clean, parts)  # the same every time, so the digest still holds
        built = await asyncio.to_thread(  # a long text takes a moment: the rest of the page goes on
            build_file,
            draft.parts,
            folder=publisher.folder,
            day=now.astimezone(UTC).date(),
            review_id=review_id,
        )
        if isinstance(built, Refusal):
            return NotNow(built.code.value, built.says)
        names = (await reply_names(self._names, self._no_names)).names  # today's list, read fresh
        if names is None:
            return _not_now(PublishCode.NAMES_OFF)
        if not leak_check([built.title, built.text], names).passed:
            return _not_now(PublishCode.LEAK)
        found = await self._at_github(workspace_id, publisher, built.path)
        if isinstance(found, NotNow):
            return found
        token, facts = found
        plan = FilePlan(review_id, facts.repo, facts.public, facts.base, built.path, built.text)
        if shown is not None and (not is_digest(shown) or shown != plan.digest):
            return _not_now(PublishCode.CHANGED)
        return _Ready(
            plan, built.title, built.links, built.names, result.outside_text, publisher, facts, token,
            draft.left_out, draft.still_in,
        )  # fmt: skip

    async def _at_github(
        self, workspace_id: UUID, publisher: PublisherRow, path: str
    ) -> tuple[SecretStr, RepoFacts] | NotNow:
        """The key and the repository as it is now, with nothing yet at ``path``; or why not."""
        token = await self._opener(key_slot(self._tenant, workspace_id))
        if token is None:
            return _not_now(PublishCode.NOT_CONNECTED)
        try:
            facts = await self._host.look(token, publisher.repo)
            if isinstance(facts, str):
                return NotNow(facts, publisher_says(facts))
            taken = await self._host.taken(token, facts.repo, path, facts.head)
        except SourceError:
            return _not_now(PublishCode.UNREACHABLE)
        if taken is None:
            return _not_now(PublishCode.UNREACHABLE)
        return _not_now(PublishCode.PATH_TAKEN) if taken else (token, facts)

    async def _stopped(self, workspace_id: UUID) -> PublishCode | None:
        """Standby, STOP ALL, the freeze, or the publisher switched off (unreadable switches: STOP ALL)."""
        if self._standby():
            return PublishCode.STANDBY
        switches = await load_kill_switches(self._db, self._tenant)
        if switches.stop_all:
            return PublishCode.STOP_ALL
        if workspace_id in switches.frozen_projects:
            return PublishCode.WORKSPACE_FROZEN
        return None if await self._switched_on() else PublishCode.SWITCHED_OFF

    async def _halted(self, workspace_id: UUID, begun_with: PublisherRow) -> bool:
        """Whether to stop between two writes: a brake, or a publisher other than the one it began with."""
        if await self._stopped(workspace_id) is not None:
            return True
        now = await Publishers(self._db.scoped(self._tenant, workspace_id)).get()
        return now is None or (now.status, now.repo, now.changed_at) != (
            "live", begun_with.repo, begun_with.changed_at,
        )  # fmt: skip

    # ---- at most once

    async def _approved_and_sent(
        self, workspace_id: UUID, ready: _Ready, principal: Principal, user_id: UUID, signed: datetime
    ) -> PublishOutcome:
        """The row and its audit entry (one transaction), then the three writes, then how it ended."""
        plan, now = ready.plan, self._clock()
        new = NewPublication(
            publication_id=uuid4(), review_id=plan.review_id, repo=plan.repo, public=plan.public,
            base=plan.base, path=plan.path, file_hash=plan.file_hash, untrusted=ready.outside_text,
            approved_by=user_id, approved_at=now,
        )  # fmt: skip
        approved = self._draft(
            workspace_id, "publish.approved", "publish.approved", principal.actor,
            new.publication_id, now,
            allow=True, review_id=str(plan.review_id), file_hash=plan.file_hash, plan_hash=plan.digest,
            signed=signed.isoformat(), public=plan.public, outside_text=ready.outside_text,
        )  # fmt: skip
        rows = self._rows(workspace_id)
        begun = await rows.begin(new, publisher=ready.publisher, audit=self._ledger.chained(approved))
        if begun != "begun":
            code = {
                "already_live": PublishCode.ALREADY,
                "daily_cap": PublishCode.DAILY_CAP,
                "not_connected": PublishCode.NOT_CONNECTED,
            }[begun]
            return await self._refused(workspace_id, plan.review_id, _not_now(code), principal, now)
        say(self._log, "publish_approved", workspace=str(workspace_id), actor=principal.actor)
        state, code, number = await self._send(workspace_id, ready, new.publication_id)
        at = self._clock()
        action = {"opened": "publish.opened", "failed": "publish.failed", "maybe": "publish.unclear"}[state]
        ended = self._draft(workspace_id, action, code.value, principal.actor, new.publication_id, at,
                            allow=state == "opened", state=state, pull_number=number)  # fmt: skip
        if not await rows.finish(new.publication_id, state, code=code.value, pull_number=number, at=at,
                                 audit=self._ledger.chained(ended)):  # fmt: skip
            return await self._ended_already(workspace_id, new, number, principal, at)
        say(self._log, "publish_ended", workspace=str(workspace_id), outcome=state, code=code.value)
        return PublishOutcome(code.value, SAYS[code], None if number is None else pull_url(plan.repo, number))

    async def _ended_already(
        self,
        workspace_id: UUID,
        new: NewPublication,
        number: int | None,
        principal: Principal,
        at: datetime,
    ) -> PublishOutcome:
        """The row ended (closed or settled) while this was still sending: what the row says is what counts.

        A pull request opened all the same is written down in the audit log, and told with its link.
        """
        row = await self._rows(workspace_id).one(new.publication_id)
        if number is not None and (row is None or row.pull_number != number):
            late = self._draft(workspace_id, "publish.opened_late", PublishCode.OPENED_LATE.value,
                               principal.actor, new.publication_id, at, allow=True,
                               pull_number=number)  # fmt: skip
            await self._ledger.record(late)
            say(self._log, "publish_opened_late", workspace=str(workspace_id), actor=principal.actor)
            link = pull_url(new.repo, number)
            return PublishOutcome(PublishCode.OPENED_LATE.value, SAYS[PublishCode.OPENED_LATE], link)
        code = PublishCode.NO_ANSWER.value if row is None or row.code is None else row.code
        found = None if row is None or row.pull_number is None else pull_url(row.repo, row.pull_number)
        return PublishOutcome(code, _says(code), found)

    async def _send(
        self, workspace_id: UUID, ready: _Ready, publication_id: UUID
    ) -> tuple[Literal["opened", "failed", "maybe"], PublishCode, int | None]:
        """A branch, the file on it, the pull request: one attempt each, stopping at the first not done."""
        token, plan, host = ready.token, ready.plan, self._host
        repo, branch = plan.repo, branch_name(publication_id)
        writes: tuple[tuple[PublishCode, Callable[[], Awaitable[Step]]], ...] = (
            (PublishCode.BRANCH_REFUSED, lambda: host.make_branch(token, repo, branch, ready.facts.head)),
            (
                PublishCode.FILE_REFUSED,
                lambda: host.add_file(
                    token, repo, branch, plan.path, plan.content, commit_message(plan.path)
                ),
            ),
            (
                PublishCode.PULL_REFUSED,
                lambda: host.open_pull(
                    token, repo, branch, plan.base, pull_title(plan.path), pull_body(plan.path)
                ),
            ),
        )
        number: int | None = None
        for refused, write in writes:
            first = refused is PublishCode.BRANCH_REFUSED
            row = await self._rows(workspace_id).one(publication_id)  # closed or settled meanwhile: no more
            if row is None or row.state != "sending" or await self._halted(workspace_id, ready.publisher):
                return "failed", PublishCode.STOPPED if first else PublishCode.STOPPED_HALFWAY, None
            try:
                step = await write()
            except SourceError:  # refused here, before anything left
                step = Step("refused")
            if step.state == "unknown":
                return "maybe", PublishCode.NO_ANSWER, None
            if step.state == "refused":
                return "failed", _why(step, refused) if first else refused, None
            number = step.number
        return "opened", PublishCode.OPENED, number

    # ---- settling what is not clear

    async def settle(self, workspace_id: UUID) -> int:
        """Look for each publication not yet clear, by our own branch only; how many were settled.

        Nothing is sent. While the brakes are on, the publisher is not connected to that repository, or GitHub
        does not show enough to be sure, it waits for the next look.
        """
        return (await self._look(workspace_id))[0]

    async def check(self, workspace_id: UUID) -> str:
        """The same look, now, for a person who asked: what came of it, in plain words."""
        return (await self._look(workspace_id))[1]

    async def _look(self, workspace_id: UUID) -> tuple[int, str]:
        """How many were settled, and what to tell a person who asked."""
        now = self._clock()
        rows = self._rows(workspace_id)
        repo, token = await self._connected(workspace_id)
        waiting = [] if token is None else await rows.unsettled(repo)
        elsewhere = [] if waiting else await rows.unsettled(None)
        if not waiting and not elsewhere:
            return 0, "Nothing is waiting: every publication here is settled."
        ours = [r for r in waiting if _wait(r, now) <= timedelta(0)]
        if not ours:
            soonest = min(_wait(r, now) for r in waiting or elsewhere)
            minutes = -(-soonest // timedelta(minutes=1))
            if minutes > 0:
                return 0, (
                    "It is too early to tell: GitHub may still be working on it. Agent Zaaheen looks by "
                    f"itself; look again in about {minutes} minute{'' if minutes == 1 else 's'}."
                )
        stopped = await self._stopped(workspace_id)
        if stopped is not None:
            return 0, f"Not looked for now. {SAYS[stopped]}"
        if token is None or not ours:
            return 0, (
                "It cannot be looked up: GitHub publishing is no longer connected to that repository. Look "
                "on GitHub yourself."
            )
        settled = 0
        for row in ours:
            settled += await self._settled(workspace_id, rows, row, token, now)
        if settled == 0:
            return 0, (
                "Looked, but GitHub did not show enough to be sure. The repository may have been renamed "
                "or deleted, or GitHub is busy. Agent Zaaheen looks again by itself."
            )
        return settled, "Looked on GitHub. What was found is shown here."

    async def _connected(self, workspace_id: UUID) -> tuple[str | None, SecretStr | None]:
        """The repository the publisher is connected to now, and its key (each None when there is none)."""
        publisher = await Publishers(self._db.scoped(self._tenant, workspace_id)).get()
        if publisher is None or publisher.status != "live":
            return None, None
        return publisher.repo, await self._opener(key_slot(self._tenant, workspace_id))

    async def _settled(
        self, workspace_id: UUID, rows: Publications, row: PublicationRow, token: SecretStr, now: datetime
    ) -> bool:
        await rows.looked(row.publication_id, at=now)  # first, so one that always fails goes to the back
        try:
            trace = await self._host.trace(token, row.repo, row.branch)
        except SourceError:
            return False
        if trace is None:
            return False
        found = trace.number is not None
        code = (
            PublishCode.FOUND if found else PublishCode.BRANCH_ONLY if trace.branch else PublishCode.NOT_FOUND
        )
        state: Literal["opened", "failed"] = "opened" if found else "failed"
        action = "publish.opened" if found else "publish.failed"
        draft = self._draft(workspace_id, action, code.value, PUBLISHER, row.publication_id, now, allow=found,
                            state=state, settled=True, pull_number=trace.number)  # fmt: skip
        if not await rows.settle(row.publication_id, state, code=code.value, pull_number=trace.number, at=now,
                                 audit=self._ledger.chained(draft)):  # fmt: skip
            return False
        say(self._log, "publish_settled", workspace=str(workspace_id), outcome=state, code=code.value)
        return True

    # ---- closing one that GitHub can no longer tell about

    async def close_options(
        self, workspace_id: UUID, publication_id: UUID, principal: Principal
    ) -> dict[str, object] | NotNow:
        """Passkey options that sign closing exactly this one, if it may be closed now."""
        why = await self._not_closable(workspace_id, publication_id, principal, self._clock())
        if why is not None:
            return _not_now(why)
        if self._passkeys is None:
            return _not_now(PublishCode.NO_VAULT)
        try:
            return await self._passkeys.step_up_options(close_purpose(workspace_id, publication_id))
        except PasskeyError:
            return _not_now(PublishCode.NO_VAULT)

    async def close(
        self,
        workspace_id: UUID,
        publication_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> PublishOutcome:
        """End one that stayed unclear as failed, on the word of a person who looked on GitHub. Sends nothing.

        While the publisher is connected to that repository, exactly this one is looked for once more: what
        GitHub shows wins, and it is closed only when GitHub clearly says the repository is gone, renamed or
        archived. When it is not, nothing can be looked up, and the person's word is enough.
        """
        now = self._clock()

        async def refused(code: PublishCode) -> PublishOutcome:
            draft = self._draft(workspace_id, "publish.close_refused", code.value, principal.actor,
                                publication_id, now, allow=False)  # fmt: skip
            await self._ledger.record(draft)
            say(self._log, "publish_refused", workspace=str(workspace_id), actor=principal.actor,
                code=code.value)  # fmt: skip
            return PublishOutcome(code.value, SAYS[code])

        why = await self._not_closable(workspace_id, publication_id, principal, now)
        if why is not None:
            return await refused(why)
        if self._passkeys is None:
            return await refused(PublishCode.NO_VAULT)
        purpose = close_purpose(workspace_id, publication_id)
        signed = (
            None if credential is None else await self._passkeys.step_up(purpose, credential, by=principal)
        )
        if signed is None or not self._fresh(principal, signed, Operation.CLOSE_PUBLICATION):
            return await refused(PublishCode.CLOSE_FAILED)
        unclear = await self._why_not_close(workspace_id, publication_id, now)
        if unclear is not None:
            return await refused(unclear)
        closed = self._draft(workspace_id, "publish.closed", PublishCode.CLOSED.value, principal.actor,
                             publication_id, now, allow=True, state="failed",
                             signed=signed.isoformat())  # fmt: skip
        if not await self._rows(workspace_id).settle(
            publication_id, "failed", code=PublishCode.CLOSED.value, pull_number=None, at=now,
            audit=self._ledger.chained(closed),
        ):  # fmt: skip
            return await refused(PublishCode.NOT_OPEN)
        say(self._log, "publish_closed", workspace=str(workspace_id), actor=principal.actor)
        return PublishOutcome(PublishCode.CLOSED.value, SAYS[PublishCode.CLOSED])

    async def _not_closable(
        self, workspace_id: UUID, publication_id: UUID, principal: Principal, now: datetime
    ) -> PublishCode | None:
        if (
            not may_on_dashboard(principal.role, Operation.CLOSE_PUBLICATION, now)
            or principal.user_id is None
        ):
            return PublishCode.NOT_ALLOWED
        row = await self._rows(workspace_id).one(publication_id)
        if row is None or row.state not in _UNCLEAR:
            return PublishCode.NOT_OPEN
        return await self._stopped(workspace_id) if _closable(row, now) else PublishCode.TOO_SOON

    async def _why_not_close(  # noqa: PLR0911  # one return per answer
        self, workspace_id: UUID, publication_id: UUID, now: datetime
    ) -> PublishCode | None:
        """Look for exactly this one, if it can be looked for: why it may not be closed, or None."""
        stopped = await self._stopped(workspace_id)  # again: signing took a while
        if stopped is not None:
            return stopped
        rows = self._rows(workspace_id)
        row = await rows.one(publication_id)
        if row is None or row.state not in _UNCLEAR:
            return PublishCode.NOT_OPEN
        repo, token = await self._connected(workspace_id)
        if repo != row.repo:
            return None  # nothing here can look it up any more
        if token is None:
            return PublishCode.CLOSE_UNCLEAR
        if await self._settled(workspace_id, rows, row, token, now):
            return PublishCode.NOT_OPEN
        try:
            seen = await self._host.look(token, row.repo)
        except SourceError:
            return PublishCode.CLOSE_UNCLEAR
        return None if seen in _GONE else PublishCode.CLOSE_UNCLEAR

    # ---- what is written down

    async def _refused(
        self, workspace_id: UUID, review_id: UUID, why: NotNow, principal: Principal, now: datetime
    ) -> PublishOutcome:
        """A refusal: nothing sent, audited with its code, plain words for the page."""
        await self._ledger.record(
            self._draft(workspace_id, "publish.refused", why.code, principal.actor, None, now, allow=False,
                        review_id=str(review_id))
        )  # fmt: skip
        say(self._log, "publish_refused", workspace=str(workspace_id), actor=principal.actor, code=why.code)
        return PublishOutcome(why.code, why.says)

    @staticmethod
    def _draft(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        workspace_id: UUID,
        action: str,
        code: str,
        actor: str,
        publication_id: UUID | None,
        now: datetime,
        *,
        allow: bool,
        **details: str | int | bool | None,
    ) -> AuditDraft:
        return AuditDraft(
            at=now,
            actor=actor,
            action=action,
            outcome=AuditOutcome.ALLOW if allow else AuditOutcome.DENY,
            reason_code=code,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=None if publication_id is None else f"publication:{publication_id}",
            details={"code": code, **details},
        )


def _why(step: Step, refused: PublishCode) -> PublishCode:
    """Why the first write was refused: it never left, the key was refused, or GitHub's own rules."""
    if step.status is None:
        return PublishCode.NOT_SENT
    return PublishCode.KEY_REFUSED if step.status in {401, 403, 429} else refused


_UNCLEAR = frozenset({"sending", "maybe"})
# What GitHub answers when a repository can no longer tell how a publication ended.
_GONE = frozenset({"publisher.repo_not_found", "publisher.repo_moved", "publisher.repo_archived"})


def _wait(row: PublicationRow, now: datetime) -> timedelta:
    """How long until GitHub is asked: a maybe soon; one still "sending" once a stop must have cut it off."""
    after = SETTLE_AFTER if row.state == "maybe" else LEFT_BEHIND
    return (row.sending_at or row.approved_at) + after - now


def _closable(row: PublicationRow, now: datetime) -> bool:
    return row.state in _UNCLEAR and now - (row.sending_at or row.approved_at) >= CLOSE_AFTER


def _view(row: PublicationRow, now: datetime) -> PublicationView:
    return PublicationView(
        publication_id=row.publication_id,
        review_id=row.review_id,
        state=row.state,
        code=row.code,
        says="Being published now." if row.code is None else _says(row.code),
        repo=row.repo,
        public=row.public,
        path=row.path,
        pull_url=None if row.pull_number is None else pull_url(row.repo, row.pull_number),
        approved_at=row.approved_at,
        finished_at=row.finished_at,
        branch=row.branch,
        may_close=_closable(row, now),
    )


__all__ = [
    "SAYS",
    "NotNow",
    "Preview",
    "PublicationView",
    "PublishCode",
    "PublishOutcome",
    "Publishing",
    "Results",
]
