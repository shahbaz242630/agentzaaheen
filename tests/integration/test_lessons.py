"""Lessons from "Not important" marks, on a real database (migration 0072, ADR-050 slice 1).

- The daily round proposes a candidate only after 3 separate clicks on 2 UTC days (a Mark all is one
  click), never from severe or L4 mail, at most 3 a week, and never again for a set-aside group.
- Owners and admins accept (with the threshold re-checked), edit (checked text), set aside, switch off and
  on, delete and export; members may not. Every change is audited.
- An Undo takes the mark and its evidence away; the lesson drops back to candidate and can no longer be
  accepted. A newer Dealt with contradicts it.
- An active lesson suggests on matching L3 emails of *Needs you* (never severe, never the holdout);
  "Mark it" records a use, "Not this one" a contradiction; enough contradictions ask to retire it.

Every address, domain and subject is made up here (example.com style).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from agentzaaheen.core.api.email_needs_you import EmailNeedsYouDesk
from agentzaaheen.core.llm_gateway import FixedNames, KnownNames, NameSource
from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.policy.lessons import LessonDesk, LessonVerdict
from agentzaaheen.core.store import AuditRows, Database, WorkspaceRow
from agentzaaheen.core.store.email import EmailMessages
from agentzaaheen.core.store.email_marks import EmailMark, EmailMarks
from agentzaaheen.core.store.email_triage import EmailTriageRows
from agentzaaheen.core.store.lesson_groups import groups_of, held_out
from agentzaaheen.core.store.lessons import EvidenceRow, Lesson, Lessons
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
from tests.unit.test_log_door_lines import lines

DAY2 = NOW + timedelta(days=1)
DAY3 = NOW + timedelta(days=2)
NEWS = "letters@news.example.com"
LIST = "<weekly.example.com>"
ROWS = (WorkspaceRow(SHOP, "shop", "Shop"), WorkspaceRow(NEXT_DOOR, "next-door", "Next door"))
WORDS = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet", "kilo")


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


async def _mail(  # the email's own fields, each with a plain default
    db: Database,
    name: str,
    *,
    sender: str = NEWS,
    list_id: str | None = LIST,
    mail_class: str = "L3",
    rule_ids: tuple[str, ...] = ("high.urgent",),
    category: str = "other",
) -> UUID:
    """One stored, sorted email of its own repeat group (the subject has no numbers in common)."""
    here = db.scoped(TENANT, SHOP)
    email = message(
        name, NOW - timedelta(hours=2), thread_id=f"t-{name}", subject=f"Digest {name}", sender=sender,
        list_id=list_id, internet_message_id=f"<{name}@mail.example.com>",
    )  # fmt: skip
    await EmailMessages(here).save_poll(
        "gmail", [email], history_id="2", code="email.read_ok", at=NOW, audit=None
    )
    async with here.connection() as conn:
        found = await conn.fetchval(
            "SELECT id FROM agentzaaheen.email_messages WHERE provider_message_id = $1", name
        )
    assert isinstance(found, UUID)
    sorted_as = classified(found, mail_class, category=category, rule_ids=rule_ids, classified_at=NOW)
    assert await EmailTriageRows(here).save(sorted_as)
    return found


def _opened(db: Database) -> Callable[[], Awaitable[Database]]:
    async def opened() -> Database:
        return db

    return opened


def _desks(
    db: Database, clock: Clock, names: NameSource | None = None
) -> tuple[LessonDesk, EmailNeedsYouDesk]:
    async def source() -> NameSource | None:
        return names

    lessons = LessonDesk(_opened(db), TENANT, clock=clock, names=source)
    return lessons, EmailNeedsYouDesk(_opened(db), TENANT, clock=clock)


async def _mark(
    needs: EmailNeedsYouDesk, clock: Clock, at: datetime, email: UUID, mark: EmailMark
) -> datetime:
    clock.at = at
    done = await needs.mark(SHOP, ADMIN, email, mark)
    assert done.marked == 1
    return at


async def _three_clicks(db: Database, needs: EmailNeedsYouDesk, clock: Clock) -> list[UUID]:
    """Three newsletter emails marked Not important: two clicks on day 1, one on day 2."""
    emails = [await _mail(db, w) for w in WORDS[:3]]
    for at, email in zip((NOW, NOW + timedelta(hours=1), DAY2), emails, strict=True):
        await _mark(needs, clock, at, email, EmailMark.NOT_IMPORTANT)
    return emails


async def _only(lessons: LessonDesk) -> Lesson:
    found = await lessons.listed(SHOP, OWNER)
    assert found is not None
    (one,) = found
    return one


async def _actions(db: Database) -> list[str]:
    return [r.action for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action.startswith("lesson.")]


def test_three_clicks_on_two_days_propose_one_candidate_and_never_from_severe_mail(
    test_db: ScratchDb,
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)
            lessons, needs = _desks(db, clock)
            # Severe (an L3 with a severe rule) and L4 mail of the same sender: marked, never evidence.
            for n, (cls, rules) in enumerate((("L3", ("severe.money",)), ("L4", ("high.urgent",))) * 2):
                email = await _mail(db, f"risky{WORDS[n]}", mail_class=cls, rule_ids=rules)
                await _mark(
                    needs, clock, NOW + timedelta(days=n % 2, hours=n), email, EmailMark.NOT_IMPORTANT
                )
            emails = [await _mail(db, w) for w in WORDS[:2]]
            await _mark(needs, clock, NOW, emails[0], EmailMark.NOT_IMPORTANT)
            await _mark(needs, clock, DAY2, emails[1], EmailMark.NOT_IMPORTANT)
            clock.at = DAY3
            assert (await lessons.round(SHOP, "shop")).proposed == 0  # two clicks: not yet
            third = await _mail(db, WORDS[2])
            await _mark(needs, clock, DAY3, third, EmailMark.NOT_IMPORTANT)
            done = await lessons.round(SHOP, "shop")
            assert done.proposed == 1
            one = await _only(lessons)
            assert (one.status, one.trust, one.clicks, one.days, one.emails) == (
                "candidate",
                "trusted",
                3,
                3,
                3,
            )
            assert (one.sender_domain, one.list_id, one.category) == ("news.example.com", LIST, "other")
            assert one.text == (
                "Emails sorted as Other, from the same sender domain and mailing list, were marked "
                "Not important 3 times on 3 days."
            )
            assert "example" not in one.text
            assert (await lessons.round(SHOP, "shop")).proposed == 0  # one lesson per group
            verdict, rows = await lessons.evidence(SHOP, ADMIN, one.id)
            marked = {r.message_id for r in rows if isinstance(r, EvidenceRow)}
            assert (verdict, marked) == (LessonVerdict.DONE, {*emails, third})
            assert await _actions(db) == ["lesson.proposed"]
            # Next door sees nothing of it (the wall).
            assert await Lessons(db.scoped(TENANT, NEXT_DOOR)).listed() == []

    run(body())


def test_a_mark_all_is_one_click_however_many_emails_it_takes(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)
            lessons, needs = _desks(db, clock)
            for w in WORDS[:5]:
                await _mail(db, w)
            pressed = await EmailMarks(db.scoped(TENANT, SHOP)).mark_all(
                EmailMark.NOT_IMPORTANT, before=NOW, by=ADMIN.actor, at=NOW,
                audit=lambda _done: Ledger(db, TENANT).chained(draft("email.marked_all")),
            )  # fmt: skip
            assert pressed.marked == 5
            await _mark(needs, clock, DAY2, await _mail(db, WORDS[5]), EmailMark.NOT_IMPORTANT)
            clock.at = DAY3
            assert (await lessons.round(SHOP, "shop")).proposed == 0  # 6 emails, but only 2 clicks
            await _mark(needs, clock, DAY3, await _mail(db, WORDS[6]), EmailMark.NOT_IMPORTANT)
            assert (await lessons.round(SHOP, "shop")).proposed == 1
            one = await _only(lessons)
            assert (one.clicks, one.emails) == (3, 7)

    run(body())


def test_accept_rechecks_and_an_undo_sends_the_lesson_back_to_candidate(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)
            names = FixedNames(KnownNames.of(["Zorblax Quentaro"], lambda text: text.encode()))
            lessons, needs = _desks(db, clock, names)
            emails = await _three_clicks(db, needs, clock)
            clock.at = DAY3
            await lessons.round(SHOP, "shop")
            lesson = await _only(lessons)
            refused = await lessons.accept(SHOP, MEMBER, lesson.id, None)
            assert refused.verdict is LessonVerdict.NOT_ALLOWED
            for text in (
                "See https://news.example.com",
                "Mail from Zorblax Quentaro rarely needs you.",
                "x" * 301,
            ):
                assert (
                    await lessons.accept(SHOP, ADMIN, lesson.id, text)
                ).verdict is LessonVerdict.TEXT_REFUSED
            accepted = await lessons.accept(SHOP, ADMIN, lesson.id, " Newsletters rarely need you. ")
            assert accepted.verdict is LessonVerdict.DONE
            assert accepted.lesson is not None
            assert (accepted.lesson.status, accepted.lesson.text) == (
                "active",
                "Newsletters rarely need you.",
            )
            assert accepted.lesson.decided_by == ADMIN.actor
            again = await lessons.accept(SHOP, ADMIN, lesson.id, None)
            assert again.verdict is LessonVerdict.WRONG_STATUS
            # Undo the day-2 click: the mark goes, its evidence with it (ON DELETE CASCADE).
            clock.at = DAY3
            undone = await needs.unmark(SHOP, ADMIN, emails[2], DAY2)
            assert undone.marked == 1
            assert (await _only(lessons)).emails == 2
            done = await lessons.round(SHOP, "shop")
            assert done.back_to_candidate == 1
            assert (await _only(lessons)).status == "candidate"
            gone = await lessons.accept(SHOP, ADMIN, lesson.id, None)
            assert gone.verdict is LessonVerdict.EVIDENCE_GONE
            actions = await _actions(db)
            assert actions.count("lesson.accepted") == 7  # member, 3 texts, done, again, evidence gone
            assert "lesson.edited" in actions
            assert "lesson.back_to_candidate" in actions
            audited = [
                r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action.startswith("lesson.")
            ]
            assert "news.example.com" not in str([(r.details, r.target_ref) for r in audited])

    run(body())


def test_a_newer_dealt_with_contradicts_and_switch_on_rechecks(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)
            lessons, needs = _desks(db, clock)
            await _three_clicks(db, needs, clock)
            clock.at = DAY3
            await lessons.round(SHOP, "shop")
            lesson = await _only(lessons)
            assert (await lessons.accept(SHOP, OWNER, lesson.id, None)).verdict is LessonVerdict.DONE
            assert (await lessons.switch_off(SHOP, OWNER, lesson.id)).verdict is LessonVerdict.DONE
            assert (await lessons.switch_off(SHOP, OWNER, lesson.id)).verdict is LessonVerdict.WRONG_STATUS
            await _mark(
                needs, clock, DAY3 + timedelta(hours=1), await _mail(db, WORDS[4]), EmailMark.DEALT_WITH
            )
            assert (await lessons.switch_on(SHOP, OWNER, lesson.id)).verdict is LessonVerdict.EVIDENCE_GONE
            assert (await lessons.set_aside(SHOP, OWNER, lesson.id)).verdict is LessonVerdict.DONE
            # More clicks later: a set-aside group is never proposed again.
            await _mark(
                needs, clock, DAY3 + timedelta(days=2), await _mail(db, WORDS[5]), EmailMark.NOT_IMPORTANT
            )
            clock.at = DAY3 + timedelta(days=9)
            assert (await lessons.round(SHOP, "shop")).proposed == 0
            assert (await _only(lessons)).status == "set_aside"
            assert (await lessons.set_aside(SHOP, OWNER, lesson.id)).verdict is LessonVerdict.WRONG_STATUS

    run(body())


def test_at_most_three_new_candidates_a_week(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)
            lessons, needs = _desks(db, clock)
            for g in range(5):  # five kinds of mail from five senders, each marked 3 + g times
                for n in range(3 + g):
                    email = await _mail(db, f"g{WORDS[g]}{WORDS[n]}", sender=f"news@s{WORDS[g]}.example.com")
                    await _mark(
                        needs, clock, NOW + timedelta(days=n % 2, hours=n), email, EmailMark.NOT_IMPORTANT
                    )
            clock.at = DAY3
            assert await lessons.round_all(ROWS) == 3
            found = await lessons.listed(SHOP, OWNER)
            assert found is not None
            assert sorted(x.clicks for x in found) == [5, 6, 7]  # the most clicked first
            assert (await lessons.round(SHOP, "shop")).proposed == 0  # the week is full
            clock.at = DAY3 + timedelta(days=8)
            assert (await lessons.round(SHOP, "shop")).proposed == 2

    run(body())


def test_suggestions_on_needs_you_mark_it_and_not_this_one(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)
            lessons, needs = _desks(db, clock)
            await _three_clicks(db, needs, clock)
            clock.at = DAY3
            await lessons.round(SHOP, "shop")
            lesson = await _only(lessons)
            fresh = [await _mail(db, w) for w in WORDS[3:10]]
            severe = await _mail(db, "severeone", rule_ids=("severe.money",))
            other = await _mail(db, "otherone", sender="someone@elsewhere.example.com")
            page = await needs.page(SHOP, OWNER)
            assert all(r.suggestion is None for r in page.rows)  # a candidate suggests nothing
            await lessons.accept(SHOP, ADMIN, lesson.id, None)
            page = await needs.page(SHOP, OWNER)
            hinted = {r.id: r.suggestion for r in page.rows}
            for email in fresh:
                assert (hinted[email] is None) == held_out(email)  # the holdout never gets one
            assert hinted[severe] is None
            assert hinted[other] is None
            shown = [e for e in fresh if hinted[e] is not None]
            assert len(shown) >= 3  # 7 emails, ~10% held out
            first = hinted[shown[0]]
            assert first is not None
            assert (first.lesson_id, first.count) == (lesson.id, 3)
            # "Mark it": the mark with the lesson's id records one use; a second press records none.
            await needs.mark(SHOP, ADMIN, shown[0], EmailMark.NOT_IMPORTANT, lesson_id=lesson.id)
            await needs.unmark(SHOP, ADMIN, shown[0], DAY3)
            await needs.mark(SHOP, ADMIN, shown[0], EmailMark.NOT_IMPORTANT, lesson_id=lesson.id)
            await needs.mark(SHOP, ADMIN, shown[1], EmailMark.DEALT_WITH, lesson_id=lesson.id)  # not a use
            now = await _only(lessons)
            assert (now.used, now.helped, now.contradicted) == (1, 1, 0)
            assert now.last_used_at == DAY3
            # "Not this one": a contradiction each, once per email; members may not.
            assert await lessons.dismiss(SHOP, MEMBER, lesson.id, shown[2]) is LessonVerdict.NOT_ALLOWED
            assert await lessons.dismiss(SHOP, ADMIN, lesson.id, shown[2]) is LessonVerdict.DONE
            assert await lessons.dismiss(SHOP, ADMIN, lesson.id, shown[2]) is LessonVerdict.DONE
            assert (await _only(lessons)).contradicted == 1
            assert await lessons.dismiss(SHOP, ADMIN, lesson.id, other) is LessonVerdict.DONE
            assert await lessons.dismiss(SHOP, ADMIN, UUID(int=5), other) is LessonVerdict.UNKNOWN
            done = await lessons.round(SHOP, "shop")
            assert done.retire_suggested == 1
            assert (await _only(lessons)).retire_suggested
            assert (await lessons.round(SHOP, "shop")).retire_suggested == 0  # asked once
            assert await lessons.switch_off(SHOP, ADMIN, lesson.id)
            assert await lessons.dismiss(SHOP, ADMIN, lesson.id, shown[3]) is LessonVerdict.WRONG_STATUS
            assert all(r.suggestion is None for r in (await needs.page(SHOP, OWNER)).rows)
            actions = await _actions(db)
            assert actions.count("lesson.used") == 1
            # The member, two recorded (the repeat is not), the unknown lesson, the switched-off one.
            assert actions.count("lesson.dismissed") == 5
            assert "lesson.retire_suggested" in actions

    run(body())


def test_unused_for_90_days_asks_to_retire(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)
            lessons, needs = _desks(db, clock)
            await _three_clicks(db, needs, clock)
            clock.at = DAY3
            await lessons.round(SHOP, "shop")
            lesson = await _only(lessons)
            await lessons.accept(SHOP, OWNER, lesson.id, None)
            assert (await lessons.round(SHOP, "shop")).retire_suggested == 0
            clock.at = DAY3 + timedelta(days=91)
            assert (await lessons.round(SHOP, "shop")).retire_suggested == 1
            # Accepting it again (after a switch off and on) starts fresh.
            await lessons.switch_off(SHOP, OWNER, lesson.id)
            on = await lessons.switch_on(SHOP, OWNER, lesson.id)
            assert on.lesson is not None
            assert not on.lesson.retire_suggested

    run(body())


def test_members_read_nothing_delete_and_export_are_audited(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)
            lessons, needs = _desks(db, clock)
            await _three_clicks(db, needs, clock)
            clock.at = DAY3
            await lessons.round(SHOP, "shop")
            lesson = await _only(lessons)
            assert await lessons.listed(SHOP, MEMBER) is None
            assert (await lessons.evidence(SHOP, MEMBER, lesson.id))[0] is LessonVerdict.NOT_ALLOWED
            assert (await lessons.evidence(SHOP, OWNER, UUID(int=5)))[0] is LessonVerdict.UNKNOWN
            assert await lessons.export(SHOP, MEMBER) is None
            exported = await lessons.export(SHOP, OWNER)
            assert [x.id for x in exported or []] == [lesson.id]
            assert await lessons.delete(SHOP, MEMBER, lesson.id) is LessonVerdict.NOT_ALLOWED
            assert await lessons.delete(SHOP, OWNER, lesson.id) is LessonVerdict.DONE
            assert await lessons.delete(SHOP, OWNER, lesson.id) is LessonVerdict.UNKNOWN
            assert (await lessons.set_aside(SHOP, OWNER, lesson.id)).verdict is LessonVerdict.UNKNOWN
            assert await lessons.listed(SHOP, OWNER) == []
            async with db.scoped(TENANT, SHOP).connection() as conn:
                assert await conn.fetchval("SELECT count(*) FROM agentzaaheen.lesson_evidence") == 0
            actions = await _actions(db)
            assert actions.count("lesson.exported") == 2
            assert actions.count("lesson.deleted") == 3

    run(body())


def test_an_unreadable_name_list_refuses_an_edit(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)

            async def broken() -> NameSource | None:
                raise RuntimeError("down")

            lessons = LessonDesk(_opened(db), TENANT, clock=clock, names=broken)
            _, needs = _desks(db, clock)
            await _three_clicks(db, needs, clock)
            clock.at = DAY3
            await lessons.round(SHOP, "shop")
            lesson = await _only(lessons)
            assert (
                await lessons.accept(SHOP, OWNER, lesson.id, "Fine words.")
            ).verdict is LessonVerdict.TEXT_REFUSED
            assert (await lessons.accept(SHOP, OWNER, lesson.id, None)).verdict is LessonVerdict.DONE

    run(body())


def test_one_workspace_failing_never_stops_the_round(capsys: pytest.CaptureFixture[str]) -> None:
    async def down() -> Database:
        raise RuntimeError("down")

    lessons = LessonDesk(down, TENANT, clock=Clock(NOW))
    assert run(lessons.round_all(ROWS)) == 0  # each said, none raised
    said = lines(capsys, "lesson_round_failed")
    assert [line["project"] for line in said] == ["shop", "next-door"]
    assert "in project shop." in said[0]["what"]  # the address, never the id, in the sentence


def test_the_store_changes_nothing_when_nothing_fits(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            clock = Clock(NOW)
            lessons, needs = _desks(db, clock)
            await _three_clicks(db, needs, clock)
            clock.at = DAY3
            await lessons.round(SHOP, "shop")
            lesson = await _only(lessons)
            rows = Lessons(db.scoped(TENANT, SHOP))
            ledger = Ledger(db, TENANT)
            (group,) = groups_of(await rows.facts()).values()
            entry = ledger.chained(draft("lesson.proposed"))
            assert not await rows.propose(UUID(int=7), group, "Again.", at=DAY3, audit=entry)  # one per group
            assert await rows.add_evidence(lesson.id, []) == 0
            assert (
                await rows.add_evidence(lesson.id, [e.message_id for e in group.evidence]) == 0
            )  # kept already
            assert not await rows.move(
                lesson.id, to="off", allowed_from=("active",), by=OWNER.actor, at=DAY3, audits=[entry]
            )
            assert not await rows.back_to_candidate(lesson.id, at=DAY3, audit=entry)  # not active
            assert await rows.suggestions([]) == {}
            held = next(UUID(int=n) for n in range(100) if held_out(UUID(int=n)))
            assert await rows.suggestions([held]) == {}
            assert await rows.suggestions([group.evidence[0].message_id]) == {}  # no active lesson
            assert await _actions(db) == ["lesson.proposed"]  # nothing above was audited

    run(body())
