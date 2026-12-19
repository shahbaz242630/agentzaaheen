"""Mark all as Not important, on a real database (19 Dec 2026).

- The list's read gives an owner or admin the confirm numbers: every email waiting up to that moment (old ones
  too), how many from the list's window, how many older, how many severe. Members see none of it.
- A press needs that person's own passkey signed for exactly its workspace, mark and moment; then every email
  waiting up to that moment is marked Not important in one go, with one moment, audited once. An email that
  came after the moment, an L0 one, one marked before and next door's are never touched. The class never
  changes.
- Undo names the press's moment and puts every one of them back; another person's Undo puts back nothing.
- Every refusal (not theirs, a mark other than Not important, a moment still to come, a signature that does
  not fit or is stale) is audited and marks nothing. A press marks at most the cap, the oldest first.

Every address is example.com; every name is made up here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

import pytest

from agentzaaheen.core.api.email_mark_all import (
    BAD_TIME,
    MARK_ALL_ACTION,
    MARKED_ALL,
    NEEDS_PASSKEY,
    NONE_TO_UNDO,
    NOT_ALLOWED,
    NOTHING_WAITING,
    ONLY_NOT_IMPORTANT,
    PASSKEY_FAILED,
    UNDO_ALL_ACTION,
    UNDONE_ALL,
    mark_all_purpose,
)
from agentzaaheen.core.api.email_needs_you import EmailNeedsYouDesk
from agentzaaheen.core.policy import Ledger, Principal
from agentzaaheen.core.store import AuditRow, AuditRows, Database
from agentzaaheen.core.store.email import EmailMessages
from agentzaaheen.core.store.email_marks import MAX_MARK_ALL, EmailMark, EmailMarks
from agentzaaheen.core.store.email_report import EmailReportRows
from agentzaaheen.core.store.email_triage import EmailTriageRows
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.integration.conftest import ScratchDb, open_db, run
from tests.integration.test_email_sends import (
    NEXT_DOOR,
    NOW,
    SHOP,
    TENANT,
    _reader,
    _workspaces,  # noqa: F401  # the autouse fixture: the tenant and both workspaces exist first
)
from tests.integration.test_email_store import draft, message
from tests.integration.test_email_triage_store import classified

LOOKED = NOW - timedelta(hours=1)  # when the page read the list: the press's ``before``
SIGNED: dict[str, object] = {"id": "signed"}
CUSTOMER = "customer@example.com"


class Signer:
    """Windows Hello in a test: it signs only the purpose its last options were made for."""

    def __init__(self, at: datetime = NOW) -> None:
        self.at = at
        self.issued: str | None = None

    async def step_up_options(self, purpose: str, by: Principal | None = None) -> dict[str, object]:
        self.issued = purpose
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return self.at if answer == SIGNED and purpose == self.issued else None


def _desk(db: Database, signer: Signer | None, at: datetime = NOW) -> EmailNeedsYouDesk:
    async def opened() -> Database:
        return db

    async def passkeys() -> Signer:
        assert signer is not None
        return signer

    return EmailNeedsYouDesk(opened, TENANT, clock=lambda: at, passkeys=None if signer is None else passkeys)


async def _received(db: Database, name: str, ago: timedelta, mail_class: str, workspace: UUID = SHOP) -> UUID:
    here = db.scoped(TENANT, workspace)
    # Each its own repeat group: subjects differ in words, not only in numbers.
    email = message(name, NOW - ago, thread_id=f"t-{name}", subject=f"Notice {name}",
                    internet_message_id=f"<{name}@mail.example.com>")  # fmt: skip
    await EmailMessages(here).save_poll(
        "gmail", [email], history_id="2", code="email.read_ok", at=NOW, audit=None
    )
    async with here.connection() as conn:
        found = await conn.fetchval(
            "SELECT id FROM agentzaaheen.email_messages WHERE provider_message_id = $1", name
        )
    assert isinstance(found, UUID)
    assert await EmailTriageRows(here).save(classified(found, mail_class, classified_at=NOW))
    return found


async def _inbox(db: Database) -> dict[str, UUID]:
    """Old and new waiting emails, one that came after the page looked, an L0 one and one next door."""
    await _reader(db)
    await _reader(db, NEXT_DOOR)
    return {
        "old_severe": await _received(db, "oa", timedelta(days=40), "L4"),
        "old_high": await _received(db, "ob", timedelta(days=9), "L3"),
        "new_severe": await _received(db, "na", timedelta(hours=3), "L4"),
        "new_high": await _received(db, "nb", timedelta(hours=2), "L3"),
        "after": await _received(db, "aa", timedelta(minutes=30), "L4"),  # came after the page looked
        "routine": await _received(db, "ra", timedelta(days=3), "L0"),
        "next_door": await _received(db, "xa", timedelta(days=2), "L4", NEXT_DOOR),
    }


def _audited(rows: list[AuditRow], action: str) -> list[AuditRow]:
    return [r for r in rows if r.action == action]


def test_the_list_gives_owners_and_admins_the_confirm_numbers(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _inbox(db)
            for who in (OWNER, ADMIN):
                page = await _desk(db, Signer(), LOOKED).page(SHOP, who)
                assert page.may_mark_all
                waiting = page.all_waiting
                assert waiting is not None
                assert (waiting.as_of, waiting.limit) == (LOOKED, MAX_MARK_ALL)
                assert (waiting.total, waiting.recent, waiting.older, waiting.severe) == (4, 2, 2, 2)
            member = await _desk(db, Signer(), LOOKED).page(SHOP, MEMBER)
            assert (member.may_mark_all, member.all_waiting) == (False, None)
            unsigned = await _desk(db, None, LOOKED).page(SHOP, OWNER)  # no passkeys here: no Mark all
            assert (unsigned.may_mark_all, unsigned.all_waiting) == (False, None)

    run(body())


def test_a_signed_press_marks_everything_waiting_up_to_its_moment_and_undo_brings_it_back(
    test_db: ScratchDb,
) -> None:
    async def body() -> None:  # one press and its undo, step by step
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            marks = EmailMarks(db.scoped(TENANT, SHOP))
            before_press = _desk(db, Signer(), NOW - timedelta(minutes=10))
            earlier = await before_press.mark(SHOP, OWNER, ids["new_high"], EmailMark.DEALT_WITH)
            assert earlier.marked == 1
            signer = Signer()
            desk = _desk(db, signer)
            # Without a signature it asks for one, and nothing is written.
            asked = await desk.mark_all(SHOP, ADMIN, EmailMark.NOT_IMPORTANT, LOOKED, None)
            assert asked.verdict == NEEDS_PASSKEY
            refused, options = await desk.mark_all_options(SHOP, ADMIN, EmailMark.NOT_IMPORTANT, LOOKED)
            purpose = mark_all_purpose(SHOP, EmailMark.NOT_IMPORTANT, LOOKED)
            assert (refused, options) == (None, {"challenge": purpose})
            done = await desk.mark_all(SHOP, ADMIN, EmailMark.NOT_IMPORTANT, LOOKED, SIGNED)
            assert (done.verdict, done.marked, done.remaining, done.at) == (MARKED_ALL, 3, 0, NOW)
            for name in ("old_severe", "old_high", "new_severe"):
                assert await marks.mark_of(ids[name]) is EmailMark.NOT_IMPORTANT
            assert await marks.mark_of(ids["new_high"]) is EmailMark.DEALT_WITH  # its first mark stays
            assert await marks.mark_of(ids["after"]) is None  # came after the page looked
            assert await marks.mark_of(ids["routine"]) is None  # never waited
            assert await EmailMarks(db.scoped(TENANT, NEXT_DOOR)).mark_of(ids["next_door"]) is None
            kept = await EmailTriageRows(db.scoped(TENANT, SHOP)).one(ids["old_severe"])
            assert kept is not None
            assert kept.mail_class == "L4"  # the class never changes
            rows = EmailReportRows(db.scoped(TENANT, SHOP))
            assert await rows.waiting_for_a_person(since=NOW - timedelta(days=60)) == 1  # only "after"
            # Pressed again with the same signature: it was used; nothing more to mark anyway.
            again = await _desk(db, signer).page(SHOP, ADMIN)
            assert again.all_waiting is not None
            assert again.all_waiting.total == 1
            audit = _audited(await AuditRows(db.scoped(TENANT)).all_rows(), MARK_ALL_ACTION)
            assert [(r.reason_code, r.details) for r in audit] == [
                (MARKED_ALL, {"mark": "not_important", "count": 3, "remaining": 0})
            ]
            assert CUSTOMER not in str(audit)
            # Another person's Undo of that moment puts nothing back; the presser's puts back all three.
            other = await desk.undo_mark_all(SHOP, OWNER, NOW)
            assert (other.verdict, other.marked) == (NONE_TO_UNDO, 0)
            undone = await desk.undo_mark_all(SHOP, ADMIN, NOW)
            assert (undone.verdict, undone.marked) == (UNDONE_ALL, 3)
            for name in ("old_severe", "old_high", "new_severe"):
                assert await marks.mark_of(ids[name]) is None
            assert await marks.mark_of(ids["new_high"]) is EmailMark.DEALT_WITH  # another click: kept
            refused_undo = await desk.undo_mark_all(SHOP, MEMBER, NOW)
            assert refused_undo.verdict == NOT_ALLOWED
            undo_audit = _audited(await AuditRows(db.scoped(TENANT)).all_rows(), UNDO_ALL_ACTION)
            assert [(r.reason_code, r.details["count"]) for r in undo_audit] == [
                (NONE_TO_UNDO, 0),
                (UNDONE_ALL, 3),
                (NOT_ALLOWED, 0),
            ]

    run(body())


def test_every_refusal_is_audited_and_marks_nothing(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            signer = Signer()
            desk = _desk(db, signer)
            # Not theirs: a member, or nobody's without passkeys here.
            assert (await desk.mark_all_options(SHOP, MEMBER, EmailMark.NOT_IMPORTANT, LOOKED)) == (
                NOT_ALLOWED,
                {},
            )
            member = await desk.mark_all(SHOP, MEMBER, EmailMark.NOT_IMPORTANT, LOOKED, SIGNED)
            assert member.verdict == NOT_ALLOWED
            no_keys = await _desk(db, None).mark_all(SHOP, OWNER, EmailMark.NOT_IMPORTANT, LOOKED, SIGNED)
            assert no_keys.verdict == NOT_ALLOWED
            # Only Not important in bulk; never a moment still to come.
            assert (await desk.mark_all_options(SHOP, OWNER, EmailMark.DEALT_WITH, LOOKED))[
                0
            ] == ONLY_NOT_IMPORTANT
            dealt = await desk.mark_all(SHOP, OWNER, EmailMark.DEALT_WITH, LOOKED, SIGNED)
            assert dealt.verdict == ONLY_NOT_IMPORTANT
            later = NOW + timedelta(minutes=1)
            assert (await desk.mark_all_options(SHOP, OWNER, EmailMark.NOT_IMPORTANT, later))[0] == BAD_TIME
            assert (
                await desk.mark_all(SHOP, OWNER, EmailMark.NOT_IMPORTANT, later, SIGNED)
            ).verdict == BAD_TIME
            # A signature for another moment, a bad one, or a stale one does not fit this press.
            await desk.mark_all_options(SHOP, OWNER, EmailMark.NOT_IMPORTANT, LOOKED - timedelta(seconds=1))
            moved = await desk.mark_all(SHOP, OWNER, EmailMark.NOT_IMPORTANT, LOOKED, SIGNED)
            assert moved.verdict == PASSKEY_FAILED
            await desk.mark_all_options(SHOP, OWNER, EmailMark.NOT_IMPORTANT, LOOKED)
            forged = await desk.mark_all(SHOP, OWNER, EmailMark.NOT_IMPORTANT, LOOKED, {"id": "forged"})
            assert forged.verdict == PASSKEY_FAILED
            signer.at = NOW - timedelta(minutes=20)
            stale = await desk.mark_all(SHOP, OWNER, EmailMark.NOT_IMPORTANT, LOOKED, SIGNED)
            assert stale.verdict == NOT_ALLOWED
            marks = EmailMarks(db.scoped(TENANT, SHOP))
            assert {await marks.mark_of(i) for i in ids.values()} == {None}
            audit = _audited(await AuditRows(db.scoped(TENANT)).all_rows(), MARK_ALL_ACTION)
            assert [r.reason_code for r in audit] == [
                NOT_ALLOWED, NOT_ALLOWED, ONLY_NOT_IMPORTANT, BAD_TIME,
                PASSKEY_FAILED, PASSKEY_FAILED, NOT_ALLOWED,
            ]  # fmt: skip
            assert {r.outcome for r in audit} == {"deny"}

    run(body())


def test_a_press_marks_at_most_the_cap_the_oldest_first_and_says_how_many_are_left(
    test_db: ScratchDb,
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            marks = EmailMarks(db.scoped(TENANT, SHOP))
            ledger = Ledger(db, TENANT)
            done = await marks.mark_all(
                EmailMark.NOT_IMPORTANT, before=LOOKED, by=OWNER.actor, at=NOW, limit=2,
                audit=lambda _d: ledger.chained(draft("email.marked_all")),
            )  # fmt: skip
            assert (done.marked, done.remaining) == (2, 2)
            assert await marks.mark_of(ids["old_severe"]) is EmailMark.NOT_IMPORTANT
            assert await marks.mark_of(ids["old_high"]) is EmailMark.NOT_IMPORTANT
            assert await marks.mark_of(ids["new_severe"]) is None
            for wrong in (0, MAX_MARK_ALL + 1):
                with pytest.raises(ValueError, match="mark 1 to"):
                    await marks.mark_all(
                        EmailMark.NOT_IMPORTANT, before=LOOKED, by=OWNER.actor, at=NOW, limit=wrong,
                        audit=lambda _d: ledger.chained(draft("email.marked_all")),
                    )  # fmt: skip
            # Nothing waiting up to an early moment: nothing marked, and it says so.
            desk = _desk(db, signer := Signer())
            early = NOW - timedelta(days=100)
            await desk.mark_all_options(SHOP, OWNER, EmailMark.NOT_IMPORTANT, early)
            none = await desk.mark_all(SHOP, OWNER, EmailMark.NOT_IMPORTANT, early, SIGNED)
            assert (none.verdict, none.marked, none.at) == (NOTHING_WAITING, 0, None)
            assert signer.issued == mark_all_purpose(SHOP, EmailMark.NOT_IMPORTANT, early)

    run(body())
