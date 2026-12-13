"""A person's mark on an email that waited for them, on a real database (migration 0059, 12 Dec 2026).

- The Email tab's "Needs you" list groups repeats (the same ``REPEAT_KEY`` Home counts with), severe first.
- "Dealt with" / "Not important" marks the email and every other email of its group still waiting, with
  its audit entry; the email then waits for nobody: not on the list, not in Home's count, not in the
  morning report. Its class never changes.
- The mark stays in its workspace (the wall), is kept once (a second mark changes nothing), and the app
  can never change one.
- Undo / Unmark (0061) takes back the marks of the whole group: the emails wait again, the class is still
  untouched, both steps are audited; the "Marked" list shows the marked groups; next door's marks are
  never taken back.
- Only owners and admins read the list and mark; a refused mark is audited and marks nothing.

Every address is example.com; every name is made up here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

import asyncpg
import pytest

from agentzaaheen.core.api.email_needs_you import (
    AUDIT_ACTION,
    MARKED,
    NOT_ALLOWED,
    NOT_MARKED,
    NOTHING,
    UNMARK_ACTION,
    UNMARKED,
    EmailNeedsYouDesk,
)
from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.store import AuditRows, Database
from agentzaaheen.core.store.email_marks import EmailMark, EmailMarks
from agentzaaheen.core.store.email_report import EmailReportRows
from agentzaaheen.core.store.email_triage import EmailTriageRows
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.integration.test_email_sends import (
    NEXT_DOOR,
    NOW,
    SHOP,
    TENANT,
    _email,
    _reader,
    _workspaces,  # noqa: F401  # the autouse fixture: the tenant and both workspaces exist first
)
from tests.integration.test_email_store import draft
from tests.integration.test_email_triage_store import classified

SINCE = NOW - timedelta(days=7)
CUSTOMER = "customer@example.com"


async def _sorted(db: Database, name: str, subject: str, mail_class: str, **changes: object) -> UUID:
    email = await _email(db, name, thread=f"t-{name}", subject=subject)
    rows = EmailTriageRows(db.scoped(TENANT, SHOP))
    assert await rows.save(classified(email, mail_class, classified_at=NOW, **changes))
    return email


async def _inbox(db: Database) -> dict[str, UUID]:
    """Three repeats of one alert (L3), one severe payment email, one high-priority VIP email, one L0."""
    await _reader(db)
    return {
        "a1": await _sorted(
            db, "a1", "Alert at 8:05:15 AM", "L3", rule_ids=("high.urgent",), category="urgent"
        ),
        "a2": await _sorted(
            db, "a2", "Alert at 7:50:17 AM", "L3", rule_ids=("high.urgent",), category="urgent"
        ),
        "a3": await _sorted(
            db, "a3", "Alert at 7:35:02 AM", "L3", rule_ids=("high.urgent",), category="urgent"
        ),
        "pay": await _sorted(db, "pay", "Refund please", "L4"),
        "vip": await _sorted(db, "vip", "Lunch next week", "L3", rule_ids=("high.vip",), category="vip"),
        "news": await _sorted(db, "news", "Our newsletter", "L0", rule_ids=(), category="loop"),
    }


def _desk(db: Database, at: datetime = NOW) -> EmailNeedsYouDesk:
    async def opened() -> Database:
        return db

    return EmailNeedsYouDesk(opened, TENANT, clock=lambda: at)


def test_the_list_groups_repeats_severe_first(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            found = await EmailReportRows(db.scoped(TENANT, SHOP)).needs_you(since=SINCE)
            assert found.total == 3
            first, *rest = found.groups
            assert (first.message_id, first.mail_class, first.repeats) == (ids["pay"], "L4", 1)
            assert sorted(g.repeats for g in rest) == [1, 3]
            # Home counts the same groups: one each.
            rows = EmailReportRows(db.scoped(TENANT, SHOP))
            assert await rows.waiting_for_a_person(since=SINCE) == 3
            assert await rows.severe_waiting(since=SINCE) == 1
            for wrong in (0, 10_000):
                with pytest.raises(ValueError, match="list 1 to"):
                    await rows.needs_you(since=SINCE, limit=wrong)

    run(body())


def test_a_mark_takes_the_whole_group_off_and_never_changes_the_class(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            desk = _desk(db)
            done = await desk.mark(SHOP, ADMIN, ids["a2"], EmailMark.DEALT_WITH)
            assert (done.verdict, done.marked) == (MARKED, 3)  # the three repeats at once
            rows = EmailReportRows(db.scoped(TENANT, SHOP))
            assert await rows.waiting_for_a_person(since=SINCE) == 2
            marks = EmailMarks(db.scoped(TENANT, SHOP))
            assert {await marks.mark_of(ids[n]) for n in ("a1", "a2", "a3")} == {EmailMark.DEALT_WITH}
            assert await marks.mark_of(ids["vip"]) is None
            # The class is the safety record: it stays as it was.
            kept = await EmailTriageRows(db.scoped(TENANT, SHOP)).one(ids["a1"])
            assert kept is not None
            assert kept.mail_class == "L3"
            # Marked again (another person, the other mark): nothing changes, the first mark stays.
            again = await desk.mark(SHOP, OWNER, ids["a1"], EmailMark.NOT_IMPORTANT)
            assert (again.verdict, again.marked) == (NOTHING, 0)
            assert await marks.mark_of(ids["a1"]) is EmailMark.DEALT_WITH
            page = await desk.page(SHOP, OWNER)
            assert (page.may_read, page.may_mark, page.total) == (True, True, 2)
            assert [r.id for r in page.rows] == [ids["pay"], ids["vip"]]
            assert page.rows[0].why == ("mentions a payment or money",)
            assert page.rows[1].why == ("from one of your VIPs",)
            audited = [r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action == AUDIT_ACTION]
            assert [(r.reason_code, r.details["count"]) for r in audited] == [(MARKED, 3), (NOTHING, 0)]
            assert CUSTOMER not in str([r.details for r in audited])

    run(body())


def test_only_owners_and_admins_read_and_mark(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            desk = _desk(db)
            page = await desk.page(SHOP, MEMBER)
            assert (page.may_read, page.may_mark, page.rows) == (False, False, ())
            assert page.waiting_today == 3  # the counts are for everyone
            refused = await desk.mark(SHOP, MEMBER, ids["pay"], EmailMark.NOT_IMPORTANT)
            assert (refused.verdict, refused.marked) == (NOT_ALLOWED, 0)
            assert await EmailMarks(db.scoped(TENANT, SHOP)).mark_of(ids["pay"]) is None
            audited = [r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action == AUDIT_ACTION]
            assert [r.reason_code for r in audited] == [NOT_ALLOWED]

    run(body())


def test_the_wall_holds_and_the_app_never_changes_a_mark(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            ledger = Ledger(db, TENANT)
            next_door = EmailMarks(db.scoped(TENANT, NEXT_DOOR))
            marked = await next_door.mark_group(
                ids["pay"], EmailMark.DEALT_WITH, by=OWNER.actor, at=NOW,
                audit=lambda _n: ledger.chained(draft("email.marked")),
            )  # fmt: skip
            assert marked == 0  # another workspace's email: nothing
            assert await EmailReportRows(db.scoped(TENANT, SHOP)).waiting_for_a_person(since=SINCE) == 3
            shop = EmailMarks(db.scoped(TENANT, SHOP))
            assert await shop.mark_group(
                ids["pay"], EmailMark.DEALT_WITH, by=OWNER.actor, at=NOW,
                audit=lambda _n: ledger.chained(draft("email.marked")),
            ) == 1  # fmt: skip
            assert await next_door.mark_of(ids["pay"]) is None  # the wall: not even seen
            conn = await connect_as(test_db.app_url, TENANT, SHOP)
            try:
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute("UPDATE agentzaaheen.email_marks SET mark = 'not_important'")
                with pytest.raises(asyncpg.CheckViolationError):
                    await conn.execute(
                        "INSERT INTO agentzaaheen.email_marks VALUES ($1, $2, $3, 'nope', 'user:x', now())",
                        TENANT, SHOP, ids["vip"],
                    )  # fmt: skip
            finally:
                await conn.close()

    run(body())


def test_undo_takes_the_whole_group_back_and_the_marked_list_shows_it(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            desk = _desk(db)
            await desk.mark(SHOP, ADMIN, ids["a1"], EmailMark.DEALT_WITH)
            await desk.mark(SHOP, ADMIN, ids["vip"], EmailMark.NOT_IMPORTANT)
            listed = await desk.marked(SHOP, OWNER)
            assert (listed.may_read, listed.may_mark, listed.total) == (True, True, 2)
            assert [(r.id, r.mark, r.repeats) for r in listed.rows] in (
                [(ids["vip"], EmailMark.NOT_IMPORTANT, 1), (ids["a1"], EmailMark.DEALT_WITH, 3)],
                [(ids["vip"], EmailMark.NOT_IMPORTANT, 1), (ids["a2"], EmailMark.DEALT_WITH, 3)],
                [(ids["vip"], EmailMark.NOT_IMPORTANT, 1), (ids["a3"], EmailMark.DEALT_WITH, 3)],
                [(ids["a1"], EmailMark.DEALT_WITH, 3), (ids["vip"], EmailMark.NOT_IMPORTANT, 1)],
                [(ids["a2"], EmailMark.DEALT_WITH, 3), (ids["vip"], EmailMark.NOT_IMPORTANT, 1)],
                [(ids["a3"], EmailMark.DEALT_WITH, 3), (ids["vip"], EmailMark.NOT_IMPORTANT, 1)],
            )  # both marked at the same moment here: either order
            assert all(r.marked_by == ADMIN.actor for r in listed.rows)
            # Undo from any email of the group: the three repeats wait again.
            undone = await desk.unmark(SHOP, OWNER, ids["a3"], None)
            assert (undone.verdict, undone.marked) == (UNMARKED, 3)
            rows = EmailReportRows(db.scoped(TENANT, SHOP))
            assert await rows.waiting_for_a_person(since=SINCE) == 2  # the alert group and the payment
            marks = EmailMarks(db.scoped(TENANT, SHOP))
            assert {await marks.mark_of(ids[n]) for n in ("a1", "a2", "a3")} == {None}
            assert await marks.mark_of(ids["vip"]) is EmailMark.NOT_IMPORTANT
            kept = await EmailTriageRows(db.scoped(TENANT, SHOP)).one(ids["a1"])
            assert kept is not None
            assert kept.mail_class == "L3"  # the class never moved
            # Nothing left to take back: nothing happens. Marked again after an undo: it takes.
            again = await desk.unmark(SHOP, OWNER, ids["a1"], None)
            assert (again.verdict, again.marked) == (NOT_MARKED, 0)
            remarked = await desk.mark(SHOP, OWNER, ids["a1"], EmailMark.NOT_IMPORTANT)
            assert (remarked.verdict, remarked.marked) == (MARKED, 3)
            assert await marks.mark_of(ids["a2"]) is EmailMark.NOT_IMPORTANT
            audit = [r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action == UNMARK_ACTION]
            assert [(r.reason_code, r.details["count"]) for r in audit] == [(UNMARKED, 3), (NOT_MARKED, 0)]
            assert CUSTOMER not in str([r.details for r in audit])
            for wrong in (0, 10_000):
                with pytest.raises(ValueError, match="list 1 to"):
                    await marks.marked(since=SINCE, limit=wrong)

    run(body())


def test_only_owners_and_admins_unmark_and_never_next_door(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            desk = _desk(db)
            await desk.mark(SHOP, OWNER, ids["pay"], EmailMark.DEALT_WITH)
            listed = await desk.marked(SHOP, MEMBER)
            assert (listed.may_read, listed.may_mark, listed.rows) == (False, False, ())
            refused = await desk.unmark(SHOP, MEMBER, ids["pay"], None)
            assert (refused.verdict, refused.marked) == (NOT_ALLOWED, 0)
            next_door = await desk.unmark(NEXT_DOOR, OWNER, ids["pay"], None)
            assert (next_door.verdict, next_door.marked) == (NOT_MARKED, 0)
            assert await EmailMarks(db.scoped(TENANT, SHOP)).mark_of(ids["pay"]) is EmailMark.DEALT_WITH
            audit = [r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action == UNMARK_ACTION]
            assert [r.reason_code for r in audit] == [NOT_ALLOWED, NOT_MARKED]

    run(body())


def test_undo_takes_back_only_that_click_never_the_marks_of_other_days(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            first = await _desk(db).mark(SHOP, ADMIN, ids["a1"], EmailMark.DEALT_WITH)
            assert (first.marked, first.at) == (3, NOW)
            # The same alert again, marked an hour later: that click marks only the new one.
            a4 = await _sorted(db, "a4", "Alert at 9:20:00 AM", "L3", rule_ids=("high.urgent",))
            later = _desk(db, NOW + timedelta(hours=1))
            click = await later.mark(SHOP, ADMIN, a4, EmailMark.NOT_IMPORTANT)
            assert (click.marked, click.at) == (1, NOW + timedelta(hours=1))
            # Another person cannot undo that click; nor can a moment that marked nothing.
            assert (await later.unmark(SHOP, OWNER, a4, click.at)).marked == 0
            assert (await later.unmark(SHOP, ADMIN, a4, NOW + timedelta(minutes=5))).marked == 0
            # Undo of that click: only the new one waits again; the three from earlier stay marked.
            undone = await later.unmark(SHOP, ADMIN, a4, click.at)
            assert (undone.verdict, undone.marked) == (UNMARKED, 1)
            marks = EmailMarks(db.scoped(TENANT, SHOP))
            assert await marks.mark_of(a4) is None
            assert {await marks.mark_of(ids[n]) for n in ("a1", "a2", "a3")} == {EmailMark.DEALT_WITH}
            audit = [r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action == UNMARK_ACTION]
            assert audit[-1].details == {"count": 1, "undo": True}

    run(body())


def test_unmark_on_the_list_takes_back_only_the_emails_it_shows(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            ids = await _inbox(db)
            await _desk(db).mark(SHOP, ADMIN, ids["a1"], EmailMark.DEALT_WITH)
            # Ten days on, those emails are older than the list's window: nothing there to take back.
            weeks_on = _desk(db, NOW + timedelta(days=10))
            assert (await weeks_on.marked(SHOP, OWNER)).rows == ()
            gone = await weeks_on.unmark(SHOP, OWNER, ids["a1"], None)
            assert (gone.verdict, gone.marked) == (NOT_MARKED, 0)
            assert await EmailMarks(db.scoped(TENANT, SHOP)).mark_of(ids["a2"]) is EmailMark.DEALT_WITH

    run(body())
