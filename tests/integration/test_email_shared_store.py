"""An Outlook connection's shared mailboxes against the real database (migration 0063, ADR-SEC-020).

A connection remembers whether it asked for the shared-mailbox permission; its owner's list holds at most ten
shared mailboxes, each added and removed with its audit entry in the same transaction; a shared mailbox's read
keeps its own cursor and marks each email with the mailbox it came to; a removed one is never read on; a new
sign-in forgets the list; and their addresses are the team's own. The wall keeps another workspace out.
Every address is example.com; every token and id is made up.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.sdk.email import MailMessage
from agentzaaheen.core.store import Database
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.db import Connection
from agentzaaheen.core.store.email import AllEmail, EmailMessages, Mailboxes, SharedAdded, start_in
from agentzaaheen.core.store.email_report import EmailReportRows
from agentzaaheen.core.store.email_sends import EmailSends
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run

TENANT = UUID("00000000-0000-4000-8000-0000000063a1")
PROJECT = UUID("00000000-0000-4000-8000-0000000063b1")
OTHER = UUID("00000000-0000-4000-8000-0000000063b2")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
OWNER = "user:0f0f0f0f-0000-4000-8000-000000000001"
HELP, SALES = "help@example.com", "sales@example.com"
_IDS = "SELECT id, provider_message_id FROM agentzaaheen.email_messages"
_INSERT = (
    "INSERT INTO agentzaaheen.email_shared_mailboxes (tenant_id, project_id, connector, address, since,"
    " added_by, added_at) VALUES ($1, $2, 'outlook', $3, $4, $5, $4)"
)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT, OTHER))


def draft(action: str, code: str = "email_shared.added") -> AuditDraft:
    return AuditDraft(
        at=NOW, actor=OWNER, action=action, outcome=AuditOutcome.ALLOW, reason_code=code,
        correlation_id=uuid4(), project_id=PROJECT, target_ref="connector:outlook",
    )  # fmt: skip


def message(message_id: str, received: datetime = NOW) -> MailMessage:
    return MailMessage(
        message_id=message_id, thread_id="AAQkAGI2thread", received_at=received,
        sender="customer@example.org", subject="Order help", body="Hello there.",
    )  # fmt: skip


async def _start(db: Database, *, shared_read: bool, workspace: UUID = PROJECT) -> None:
    here = db.scoped(TENANT, workspace)
    async with here.write("test mailbox") as conn:
        await _started(conn, db, shared_read=shared_read, workspace=workspace)


async def _started(conn: Connection, db: Database, *, shared_read: bool, workspace: UUID) -> None:
    await start_in(conn, db.scoped(TENANT, workspace), "outlook", address="support@example.com", since=NOW,
                   history_id=None, shared_read=shared_read)  # fmt: skip


def _audit(db: Database) -> Callable[[SharedAdded], AuditBuild]:
    ledger = Ledger(db, TENANT)

    def made(verdict: SharedAdded) -> AuditBuild:
        return ledger.chained(draft("email.shared_mailbox_added", f"email_shared.{verdict}"))

    return made


async def _add(db: Database, address: str, workspace: UUID = PROJECT) -> SharedAdded:
    boxes = Mailboxes(db.scoped(TENANT, workspace))
    return await boxes.add_shared("outlook", address, by=OWNER, at=NOW, audit=_audit(db))


async def _audits(url: str) -> int:
    conn = await asyncpg.connect(url)
    try:
        return int(await conn.fetchval("SELECT count(*) FROM agentzaaheen.audit_log"))
    finally:
        await conn.close()


def test_a_connection_remembers_its_choice_and_one_made_before_never_chose(test_db: ScratchDb) -> None:
    async def body() -> tuple[bool, bool]:
        async with open_db(test_db.app_url) as db:
            boxes = Mailboxes(db.scoped(TENANT, PROJECT))
            await _start(db, shared_read=False)
            before = await boxes.get("outlook")
            await _start(db, shared_read=True)
            after = await boxes.get("outlook")
            assert before is not None
            assert after is not None
            return before.shared_read, after.shared_read

    assert run(body()) == (False, True)


def test_the_owner_lists_up_to_ten_each_audited_and_only_when_opted_in(test_db: ScratchDb) -> None:
    async def body() -> list[SharedAdded]:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=False)
            found = [await _add(db, HELP)]  # not opted in: nothing written
            await _start(db, shared_read=True)
            found += [await _add(db, HELP), await _add(db, HELP)]
            found += [await _add(db, f"box{n}@example.com") for n in range(9)]
            found.append(await _add(db, SALES))  # the eleventh
            listed = await Mailboxes(db.scoped(TENANT, PROJECT)).shared("outlook")
            assert HELP in {s.address for s in listed}
            assert len(listed) == 10
            assert {(s.added_by, s.since, s.sync_cursor) for s in listed} == {(OWNER, NOW, None)}
            return found

    before = run(_audits(test_db.admin_url))
    found = run(body())
    assert found == ["not_opted_in", "added", "already", *(["added"] * 9), "too_many"]
    assert run(_audits(test_db.admin_url)) - before == len(found)  # each add, whatever it came to


def test_a_shared_read_keeps_its_cursor_and_each_email_names_its_mailbox(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=True)
            await _add(db, HELP)
            here = db.scoped(TENANT, PROJECT)
            messages = EmailMessages(here)
            added = await messages.save_shared_poll(
                "outlook", HELP, [message("AAMkShared1")], cursor="delta:help-1", code="email.read_ok",
                at=NOW,
                audit=Ledger(db, TENANT).chained(draft("email.read_batch", "email.read_ok")),
            )  # fmt: skip
            assert added == 1
            await messages.save_poll("outlook", [message("AAMkMain1")], history_id=None, code="email.read_ok",
                                     at=NOW, audit=None, cursor="delta:main-1")  # fmt: skip
            [box] = await Mailboxes(here).shared("outlook")
            assert (box.sync_cursor, box.last_poll_at, box.last_poll_code) == (
                "delta:help-1",
                NOW,
                "email.read_ok",
            )
            assert await Mailboxes(here).shared_polled(
                "outlook", HELP, "net.auth", at=NOW + timedelta(minutes=5)
            )
            [box] = await Mailboxes(here).shared("outlook")
            assert (box.sync_cursor, box.last_poll_code) == ("delta:help-1", "net.auth")
            main = await Mailboxes(here).get("outlook")
            assert main is not None
            assert main.sync_cursor == "delta:main-1"  # each its own cursor
            # The Email tab and a reply see which mailbox each came to.
            groups = (await EmailReportRows(here).needs_you(since=NOW - timedelta(days=1))).groups
            assert groups == ()  # not classified: nothing waits yet (the mailbox column is read either way)

    run(body())

    async def mailboxes() -> dict[str, str | None]:
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            rows = await conn.fetch("SELECT provider_message_id, mailbox FROM agentzaaheen.email_messages")
            return {r["provider_message_id"]: r["mailbox"] for r in rows}
        finally:
            await conn.close()

    assert run(mailboxes()) == {"AAMkShared1": HELP, "AAMkMain1": None}


def test_a_reply_target_says_which_mailbox_its_email_came_to(test_db: ScratchDb) -> None:
    async def body() -> tuple[str | None, str | None]:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=True)
            await _add(db, HELP)
            here = db.scoped(TENANT, PROJECT)
            await EmailMessages(here).save_shared_poll("outlook", HELP, [message("AAMkShared2")],
                                                       cursor="delta:h", code="email.read_ok", at=NOW,
                                                       audit=None)  # fmt: skip
            await EmailMessages(here).save_poll("outlook", [message("AAMkMain2")], history_id=None,
                                                code="email.read_ok", at=NOW, audit=None)  # fmt: skip
            conn = await connect_as(test_db.app_url, TENANT, PROJECT)
            try:
                ids = {r["provider_message_id"]: r["id"] for r in
                       await conn.fetch(_IDS)}  # fmt: skip
            finally:
                await conn.close()
            sends = EmailSends(here)
            shared, main = await sends.target(ids["AAMkShared2"]), await sends.target(ids["AAMkMain2"])
            assert shared is not None
            assert main is not None
            return shared.mailbox, main.mailbox

    assert run(body()) == (HELP, None)


def test_removing_one_stops_its_reads_at_once_and_keeps_what_was_read(test_db: ScratchDb) -> None:
    async def body() -> tuple[bool, bool, int | None, bool]:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=True)
            await _add(db, HELP)
            here = db.scoped(TENANT, PROJECT)
            await EmailMessages(here).save_shared_poll("outlook", HELP, [message("AAMkKept")],
                                                       cursor="delta:h", code="email.read_ok", at=NOW,
                                                       audit=None)  # fmt: skip
            boxes = Mailboxes(here)
            ledger = Ledger(db, TENANT)
            removed = await boxes.remove_shared(
                "outlook", HELP, audit=lambda _: ledger.chained(draft("email.shared_mailbox_removed"))
            )
            again = await boxes.remove_shared(
                "outlook", HELP, audit=lambda _: ledger.chained(draft("email.shared_mailbox_removed"))
            )
            late = await EmailMessages(here).save_shared_poll(
                "outlook",
                HELP,
                [message("AAMkLate")],
                cursor="delta:h2",
                code="email.read_ok",
                at=NOW,
                audit=None,
            )
            polled = await boxes.shared_polled("outlook", HELP, "net.auth", at=NOW)
            return removed, again, late, polled

    assert run(body()) == (True, False, None, False)

    async def kept() -> list[str]:
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            return [
                r[0] for r in await conn.fetch("SELECT provider_message_id FROM agentzaaheen.email_messages")
            ]
        finally:
            await conn.close()

    assert run(kept()) == ["AAMkKept"]


def test_a_new_sign_in_forgets_the_list_and_the_addresses_are_our_own(test_db: ScratchDb) -> None:
    async def body() -> tuple[frozenset[str], frozenset[str], frozenset[str], int]:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=True)
            await _add(db, HELP)
            here = db.scoped(TENANT, PROJECT)
            own = await Mailboxes(here).addresses()
            of = await Mailboxes(here).addresses_of("outlook")
            everywhere = await AllEmail(db.scoped(TENANT)).addresses()
            await _start(db, shared_read=True)  # connected again
            return own, of, everywhere, len(await Mailboxes(here).shared("outlook"))

    own, of, everywhere, left = run(body())
    assert own == of == everywhere == {"support@example.com", HELP}
    assert left == 0


def test_the_wall_keeps_another_workspaces_list_out(test_db: ScratchDb) -> None:
    async def body() -> tuple[int, int]:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=True)
            await _start(db, shared_read=True, workspace=OTHER)
            await _add(db, HELP)
            seen_here = len(await Mailboxes(db.scoped(TENANT, PROJECT)).shared("outlook"))
            seen_there = len(await Mailboxes(db.scoped(TENANT, OTHER)).shared("outlook"))
            return seen_here, seen_there

    assert run(body()) == (1, 0)


@pytest.mark.parametrize("odd", ["Help@example.com", "not-an-address", "a b@example.com"])
def test_the_database_refuses_an_address_not_kept_exactly(test_db: ScratchDb, odd: str) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=True)
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            await conn.execute(
                _INSERT,
                TENANT, PROJECT, odd, NOW, OWNER,
            )  # fmt: skip
        finally:
            await conn.close()

    with pytest.raises(asyncpg.CheckViolationError):
        run(body())


def test_a_shared_mailbox_needs_its_connections_mailbox_row(test_db: ScratchDb) -> None:
    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            await conn.execute(
                _INSERT,
                TENANT, PROJECT, HELP, NOW, OWNER,
            )  # fmt: skip
        finally:
            await conn.close()

    with pytest.raises(asyncpg.ForeignKeyViolationError):
        run(body())


# ---- a shared mailbox's display name (migration 0070) ---------------------------------------------------


def test_a_display_name_is_kept_when_added_or_filled_in_once_later(test_db: ScratchDb) -> None:
    async def body() -> list[tuple[str, str | None]]:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=True)
            boxes = Mailboxes(db.scoped(TENANT, PROJECT))
            await boxes.add_shared("outlook", HELP, by=OWNER, at=NOW, audit=_audit(db), name="Help Desk Team")
            await _add(db, SALES)  # Graph gave no name: none kept
            assert await boxes.shared_named("outlook", SALES, "Sales Team") is True
            assert await boxes.shared_named("outlook", SALES, "Another Name") is False  # never changed
            assert await boxes.shared_named("outlook", "gone@example.com", "Gone") is False  # not listed
            there = Mailboxes(db.scoped(TENANT, OTHER))
            assert await there.shared_named("outlook", HELP, "Not Here") is False  # behind the wall
            return [(s.address, s.display_name) for s in await boxes.shared("outlook")]

    assert run(body()) == [(HELP, "Help Desk Team"), (SALES, "Sales Team")]


@pytest.mark.parametrize("odd", ["", "Two\nlines", "x" * 201])
def test_the_database_refuses_a_display_name_not_kept_clean(test_db: ScratchDb, odd: str) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=True)
            await _add(db, HELP)
        conn = await connect_as(test_db.app_url, TENANT, PROJECT)
        try:
            await conn.execute(
                "UPDATE agentzaaheen.email_shared_mailboxes SET display_name = $1 WHERE address = $2",
                odd,
                HELP,
            )
        finally:
            await conn.close()

    with pytest.raises(asyncpg.CheckViolationError):
        run(body())


def test_the_store_refuses_a_display_name_not_kept_clean_before_the_database(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _start(db, shared_read=True)
            await Mailboxes(db.scoped(TENANT, PROJECT)).add_shared(
                "outlook", HELP, by=OWNER, at=NOW, audit=_audit(db), name=" padded "
            )

    with pytest.raises(ValueError, match="display name"):
        run(body())
