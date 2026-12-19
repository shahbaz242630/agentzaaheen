"""A person writes a reply to one email themselves, on a real database (ADR-SEC-002 amendment d, 0069).

- Owners and admins only (``WRITE_EMAIL_REPLY``); members and viewers are refused and nothing is kept.
- The request gives the words only: the recipient is the stored email's sender (code), and a shared
  mailbox's email is answered from that shared mailbox (the stored one), exactly as an agent's draft.
- The same draft-time rules as an agent's draft: links and bare addresses refused, the customer-scoped
  leak check (another customer's name holds it), an empty name list holds it.
- It needs a live sender for that mailbox (a shared one: added with "Also reply from shared mailboxes").
- It is kept as the same ``email.draft`` proposal, naming no run and its writer (the database refuses a
  run-less action of any other kind), and it leaves only through approve and send: no passkey, no send;
  the writer may approve it with their own passkey.
- Audit entries and log lines name references and codes only, never an address or the words.

The provider is a stand-in (no network). Every address is example.com and made up here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.api.email_drafts import DraftVerdict, EmailDraftDesk
from agentzaaheen.core.api.email_needs_you import EmailNeedsYouDesk
from agentzaaheen.core.policy.email_send import SendCode
from agentzaaheen.core.store import AuditRows, Database, Records, StoreError
from agentzaaheen.core.store.email_marks import EmailMark
from agentzaaheen.core.store.email_report import MAX_RECENT, EmailReportRows
from agentzaaheen.core.store.email_triage import EmailTriageRows
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER
from tests.integration import test_email_sends as gmail
from tests.integration import test_email_shared_replies as outlook
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_email_triage_store import classified

WORDS = "Hello,\nthanks for writing. It ships today."


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, gmail.TENANT, gmail.SHOP, gmail.NEXT_DOOR))
    run(add_workspaces(test_db.app_url, outlook.TENANT, outlook.SHOP))


def _desk(db: Database, tenant: UUID, now: datetime) -> EmailDraftDesk:
    async def database() -> Database:
        return db

    return EmailDraftDesk(database, tenant, names=gmail.NAMES, clock=lambda: now)


async def _audits(db: Database, tenant: UUID) -> list[Any]:
    return [r for r in await AuditRows(db.scoped(tenant)).all_rows() if r.action.startswith("email.")]


def test_an_admin_writes_a_reply_kept_as_a_draft_that_leaves_only_with_their_passkey(
    test_db: ScratchDb,
) -> None:
    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            await gmail._reader(db)
            email_id = await gmail._email(db)
            here = db.scoped(gmail.TENANT, gmail.SHOP)
            assert await EmailTriageRows(here).save(classified(email_id, "L3", classified_at=gmail.NOW))
            desk = _desk(db, gmail.TENANT, gmail.NOW)
            no_sender = await desk.write(gmail.SHOP, email_id, WORDS, ADMIN)
            assert await gmail._sender(db)
            refused = {
                "member": await desk.write(gmail.SHOP, email_id, WORDS, MEMBER),
                "viewer": await desk.write(gmail.SHOP, email_id, WORDS, VIEWER),
                "link": await desk.write(gmail.SHOP, email_id, "See https://example.com/pay", ADMIN),
                "bare": await desk.write(gmail.SHOP, email_id, "Pay at pay-here.io today.", ADMIN),
                "markup": await desk.write(gmail.SHOP, email_id, "<b>Hi</b>", ADMIN),
                "unknown": await desk.write(gmail.SHOP, uuid4(), WORDS, ADMIN),
                "next_door": await desk.write(gmail.NEXT_DOOR, email_id, WORDS, ADMIN),  # the wall
            }
            async with here.connection() as conn:
                kept_before = await conn.fetchval("SELECT count(*) FROM agentzaaheen.actions")
            written = await desk.write(gmail.SHOP, email_id, WORDS, ADMIN)
            assert written.new_id is not None
            action = await Records(here).get_action(written.new_id)
            page = await desk.page(gmail.SHOP, ADMIN)
            world = gmail._World(db)
            unsigned = await world.sending.send(gmail.SHOP, written.new_id, None, principal=ADMIN)
            sent_before = len(world.sender.sent)
            sent = await world.sending.send(gmail.SHOP, written.new_id, gmail.SIGNED, principal=ADMIN)
            return (no_sender, refused, kept_before, written, action, page, unsigned.code, sent_before,
                    sent.code, world, await gmail._status(db, written.new_id),
                    await _audits(db, gmail.TENANT))  # fmt: skip

    (no_sender, refused, kept_before, written, action, page, unsigned, sent_before, sent, world, status,
     audits) = run(body())  # fmt: skip
    assert no_sender.verdict is DraftVerdict.NO_SENDER
    assert refused["member"].verdict is DraftVerdict.NOT_ALLOWED
    assert refused["viewer"].verdict is DraftVerdict.NOT_ALLOWED
    assert (refused["link"].verdict, refused["link"].detail) == (
        DraftVerdict.BAD_BODY,
        "email.link_not_allowed",
    )
    assert (refused["bare"].verdict, refused["bare"].detail) == (
        DraftVerdict.BAD_BODY,
        "email.link_not_allowed",
    )
    assert (refused["markup"].verdict, refused["markup"].detail) == (
        DraftVerdict.BAD_BODY,
        "email.not_plain_text",
    )
    assert refused["unknown"].verdict is DraftVerdict.EMAIL_GONE
    assert refused["next_door"].verdict is DraftVerdict.EMAIL_GONE
    assert kept_before == 0  # nothing refused was kept
    assert written.verdict is DraftVerdict.WRITTEN
    assert action is not None
    assert (action.tool, action.target_kind, action.level.value) == ("email.draft", "email_thread", "draft")
    assert action.run_id is None
    assert action.payload == {"body": WORDS, "to": gmail.CUSTOMER, "written_by": ADMIN.actor}
    assert action.leak_check_passed
    assert not action.tainted
    [shown] = page.drafts
    assert (shown.id, shown.written_by, shown.edited_by, shown.held) == (
        written.new_id,
        ADMIN.actor,
        None,
        False,
    )
    # Approve and send is E5, unchanged: no passkey, nothing sent; the writer's own passkey sends it once.
    assert (unsigned, sent_before) == (SendCode.NEEDS_PASSKEY, 0)
    assert sent is SendCode.SENT
    [(_token, reply)] = world.sender.sent
    assert (reply.sender, reply.recipient, reply.subject) == (gmail.MAILBOX, gmail.CUSTOMER, "Re: Order help")
    assert reply.body == WORDS
    assert status == ("sent", "email.sent")
    written_audits = [r for r in audits if r.action == "email.reply_written"]
    assert [r.reason_code for r in written_audits].count("email_draft.written") == 1
    assert {r.reason_code for r in written_audits} >= {"email_draft.no_sender", "email_draft.not_allowed"}
    for entry in audits:
        assert gmail.CUSTOMER not in str(entry.details)
        assert "ships today" not in str(entry.details)


def test_a_persons_reply_meets_the_leak_check_and_an_edit_keeps_its_writer(test_db: ScratchDb) -> None:
    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            world, _agents_draft, email_id = await gmail._ready_on(db)
            desk = _desk(db, gmail.TENANT, gmail.NOW)
            held = await desk.write(gmail.SHOP, email_id, "Zorblax Quentaro asked the same.", OWNER)
            assert held.new_id is not None
            refused = await world.sending.send(gmail.SHOP, held.new_id, gmail.SIGNED, principal=OWNER)
            ready = await desk.write(gmail.SHOP, email_id, WORDS, OWNER)
            again = await desk.write(gmail.SHOP, email_id, WORDS, OWNER)  # the same words: kept once
            assert ready.new_id is not None
            edited = await desk.edit(gmail.SHOP, ready.new_id, "Hello, my own better words.", ADMIN)
            assert edited.new_id is not None
            records = Records(db.scoped(gmail.TENANT, gmail.SHOP))
            return (held, await records.get_action(held.new_id), refused.code, again,
                    await records.get_action(edited.new_id))  # fmt: skip

    held, held_action, refused, again, edited = run(body())
    assert held.verdict is DraftVerdict.WRITTEN  # kept, and shown as held: never sent
    assert held_action is not None
    assert not held_action.leak_check_passed
    assert refused is SendCode.HELD
    assert again.verdict is DraftVerdict.ALREADY_DECIDED
    assert edited is not None
    assert edited.run_id is None
    assert edited.payload == {"body": "Hello, my own better words.", "to": gmail.CUSTOMER,
                              "edited_by": ADMIN.actor, "written_by": OWNER.actor}  # fmt: skip


def test_an_empty_name_list_holds_a_persons_reply_too(test_db: ScratchDb) -> None:
    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            await gmail._reader(db)
            assert await gmail._sender(db)
            email_id = await gmail._email(db)

            async def database() -> Database:
                return db

            desk = EmailDraftDesk(database, gmail.TENANT, names=None, clock=lambda: gmail.NOW)
            written = await desk.write(gmail.SHOP, email_id, WORDS, OWNER)
            assert written.new_id is not None
            return written.verdict, (await desk.page(gmail.SHOP, OWNER)).drafts

    verdict, drafts = run(body())
    assert verdict is DraftVerdict.WRITTEN
    assert [d.held for d in drafts] == [True]


def test_a_shared_mailboxs_email_is_answered_from_that_mailbox_only_when_it_can_send(
    test_db: ScratchDb,
) -> None:
    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            await outlook._reader(db)
            email_id = await outlook._shared_email(db)
            desk = _desk(db, outlook.TENANT, outlook.NOW)
            assert await outlook._sender(db, shared_send=False)
            not_shared = await desk.write(outlook.SHOP, email_id, WORDS, OWNER)
            assert await outlook._sender(db, shared_send=True)
            written = await desk.write(outlook.SHOP, email_id, WORDS, OWNER)
            assert written.new_id is not None
            world = outlook._World(db)
            sent = await world.sending.send(outlook.SHOP, written.new_id, outlook.SIGNED, principal=OWNER)
            return not_shared.verdict, written.verdict, sent.code, world.sender.sent

    not_shared, written, sent, replies = run(body())
    assert not_shared is DraftVerdict.SHARED_NO_SENDER
    assert written is DraftVerdict.WRITTEN
    assert sent is SendCode.SENT
    [(_token, reply)] = replies
    assert (reply.sender, reply.mailbox, reply.recipient) == (outlook.MAILBOX, outlook.HELP, outlook.CUSTOMER)


def test_needs_you_offers_write_a_reply_only_to_admins_and_when_a_sender_is_live(test_db: ScratchDb) -> None:
    async def body() -> list[tuple[bool, bool]]:
        async with open_db(test_db.app_url) as db:
            await gmail._reader(db)
            email_id = await gmail._email(db)
            here = db.scoped(gmail.TENANT, gmail.SHOP)
            assert await EmailTriageRows(here).save(classified(email_id, "L4", classified_at=gmail.NOW))

            async def opened() -> Database:
                return db

            desk = EmailNeedsYouDesk(opened, gmail.TENANT, clock=lambda: gmail.NOW + timedelta(minutes=1))
            seen = []
            [row] = (page := await desk.page(gmail.SHOP, ADMIN)).rows
            seen.append((page.may_write, row.reply_ready))
            assert await gmail._sender(db)
            [row] = (page := await desk.page(gmail.SHOP, OWNER)).rows
            seen.append((page.may_write, row.reply_ready))
            member = await desk.page(gmail.SHOP, MEMBER)
            seen.append((member.may_write, bool(member.rows)))
            return seen

    assert run(body()) == [(True, False), (True, True), (False, False)]


def _needs_you(db: Database, tenant: UUID, now: datetime) -> EmailNeedsYouDesk:
    async def opened() -> Database:
        return db

    return EmailNeedsYouDesk(opened, tenant, clock=lambda: now)


def test_a_reply_can_be_written_to_any_stored_email_not_only_a_waiting_one(test_db: ScratchDb) -> None:
    """An L1 email, one not classified yet and a marked one: each listed, each offered, each written."""

    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            await gmail._reader(db)
            routine = await gmail._email(db, "a1", "t1", subject="Thanks")
            unread = await gmail._email(db, "a2", "t2", subject="Question")
            marked = await gmail._email(db, "a3", "t3", subject="Refund 42")
            here = db.scoped(gmail.TENANT, gmail.SHOP)
            triage = EmailTriageRows(here)
            assert await triage.save(classified(routine, "L1", classified_at=gmail.NOW))
            assert await triage.save(classified(marked, "L3", classified_at=gmail.NOW))
            later = gmail.NOW + timedelta(minutes=1)
            lists = _needs_you(db, gmail.TENANT, later)
            assert (await lists.mark(gmail.SHOP, OWNER, marked, EmailMark.DEALT_WITH)).marked == 1
            before = await lists.recent(gmail.SHOP, OWNER)  # no sender yet: nothing could be sent
            assert await gmail._sender(db)
            recent = await lists.recent(gmail.SHOP, ADMIN)
            member = await lists.recent(gmail.SHOP, MEMBER)
            marked_list = await lists.marked(gmail.SHOP, ADMIN)
            waiting = await lists.page(gmail.SHOP, ADMIN)
            drafts = _desk(db, gmail.TENANT, later)
            written = [await drafts.write(gmail.SHOP, e, WORDS, OWNER) for e in (routine, unread, marked)]
            one = await EmailReportRows(here).recent(since=gmail.NOW - timedelta(days=7), limit=1)
            for wrong in (0, MAX_RECENT + 1):
                with pytest.raises(ValueError, match="list 1 to"):
                    await EmailReportRows(here).recent(since=gmail.NOW, limit=wrong)
            assert (len(one.emails), one.total) == (1, 3)
            return (routine, unread, marked, before, recent, member, marked_list, waiting, written)

    routine, unread, marked, before, recent, member, marked_list, waiting, written = run(body())
    assert (before.may_read, before.may_write, [r.reply_ready for r in before.rows]) == (
        True,
        True,
        [False, False, False],
    )
    assert (recent.window_days, recent.total, recent.may_write) == (7, 3, True)
    shown = {r.id: r for r in recent.rows}
    assert (shown[routine].mail_class, shown[routine].mark, shown[routine].reply_ready) == ("L1", None, True)
    assert (shown[unread].mail_class, shown[unread].reply_ready) == (None, True)  # not classified yet
    assert (shown[marked].mail_class, shown[marked].mark) == ("L3", EmailMark.DEALT_WITH)
    assert all(r.sender == gmail.CUSTOMER and not r.shared for r in recent.rows)
    assert (member.may_read, member.may_write, member.rows) == (False, False, ())
    [marked_row] = marked_list.rows
    assert (marked_list.may_write, marked_row.id, marked_row.reply_ready) == (True, marked, True)
    assert waiting.rows == ()  # the only waiting one was marked: Needs you is empty, yet it can be answered
    assert [w.verdict for w in written] == [DraftVerdict.WRITTEN] * 3


def test_recent_emails_lists_a_shared_mailboxs_email_with_where_its_reply_goes(test_db: ScratchDb) -> None:
    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            await outlook._reader(db)
            await outlook._shared_email(db)
            lists = _needs_you(db, outlook.TENANT, outlook.NOW)
            assert await outlook._sender(db, shared_send=False)
            not_shared = await lists.recent(outlook.SHOP, OWNER)
            assert await outlook._sender(db, shared_send=True)
            return not_shared, await lists.recent(outlook.SHOP, OWNER)

    not_shared, shared = run(body())
    [before], [after] = not_shared.rows, shared.rows
    assert (before.shared, before.shared_reply, before.reply_ready) == (True, False, False)
    assert (after.shared, after.shared_reply, after.reply_ready) == (True, True, True)
    assert after.mailbox == outlook.HELP


def test_the_database_lets_only_a_persons_own_reply_draft_name_no_run(test_db: ScratchDb) -> None:
    insert = """
    INSERT INTO agentzaaheen.actions (id, tenant_id, project_id, run_id, tool, level, payload, target_kind,
        target_ref, data_classes, leak_check_passed, idempotency_key, status)
    VALUES ($1, $2, $3, NULL, $4, 'draft', $5, 'email_thread', 'x', ARRAY['customer-pii'], true, $6,
        'proposed')
    """

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            here = db.scoped(gmail.TENANT, gmail.SHOP)
            person = {"body": "Hi.", "written_by": OWNER.actor}
            async with here.write("a person's reply") as conn:
                await conn.execute(insert, uuid4(), gmail.TENANT, gmail.SHOP, "email.draft", person, "k1")
            for tool, payload in (
                ("email.draft", {"body": "Hi."}),
                ("email.draft", {"body": "Hi.", "written_by": "system:ai-operator"}),
                ("email.draft", f'{{"written_by": "{OWNER.actor}"}}'),  # a JSON string, not an object
                ("mcp.call", person),
            ):
                with pytest.raises(StoreError, match="23514"):  # a check constraint
                    async with here.write("no run, not a person's reply") as conn:
                        await conn.execute(
                            insert, uuid4(), gmail.TENANT, gmail.SHOP, tool, payload, str(uuid4())
                        )

    run(body())
