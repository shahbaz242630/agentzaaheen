"""The chat writes a reply draft, on a real database (ADR-SEC-002 amendment e, 20 Dec 2026).

- The chat's door lists only the stored emails a reply could be sent to now (the Email tab's own rule:
  none before the mailbox has a live sender), with where the reply would go from.
- The draft goes through the Email tab's own route: the same lock (members refused), the same body rules,
  the recipient from the stored email; it is marked ``via: chat``, ``written_by`` the person, and tainted.
  An edit keeps both marks. Audit entries say ``via`` and never an address or the words.

The provider is a stand-in (no network). Every address is example.com and made up here.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from agentzaaheen.core.api.email_drafts import DraftVerdict, EmailDraftDesk
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.store import AuditRows, Database, Records
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.integration import test_email_sends as gmail
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tools import laptop_db
from tools.dashboard_chat_setup import LaptopSetupDoors

WORDS = "Hello,\nthanks for writing. It ships today."


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, gmail.TENANT, gmail.SHOP, gmail.NEXT_DOOR))


def _desk(db: Database, now: datetime) -> EmailDraftDesk:
    async def database() -> Database:
        return db

    return EmailDraftDesk(database, gmail.TENANT, names=gmail.NAMES, clock=lambda: now)


class _Switches:
    """The laptop's switches as the chat's door uses them: the database and the Email tab's draft route."""

    def __init__(self, db: Database, desk: EmailDraftDesk) -> None:
        self._db = db
        self._desk = desk

    async def database(self) -> Database:
        return self._db

    async def email_drafts(self) -> EmailDraftDesk:
        return self._desk


def test_the_chat_lists_emails_a_reply_can_go_to_and_writes_a_tainted_draft_through_the_email_tab(
    test_db: ScratchDb, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(laptop_db, "LAPTOP_TENANT", gmail.TENANT)

    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            await gmail._reader(db)
            email_id = await gmail._email(db)
            desk = _desk(db, gmail.NOW)
            doors = LaptopSetupDoors(load_roles(tmp_path), lambda: gmail.NOW)
            doors.bind_switches(_Switches(db, desk))  # type: ignore[arg-type]  # a stand-in for the laptop's
            before = await doors.reply_emails(gmail.SHOP)  # no sender yet: nothing could be sent
            assert await gmail._sender(db)
            listed = await doors.reply_emails(gmail.SHOP)
            next_door = await doors.reply_emails(gmail.NEXT_DOOR)  # the wall: Shop's email is not theirs
            member = await doors.write_reply(gmail.SHOP, MEMBER, email_id, WORDS)
            link = await doors.write_reply(gmail.SHOP, ADMIN, email_id, "Pay at https://pay.example.com")
            written = await doors.write_reply(gmail.SHOP, ADMIN, email_id, WORDS)
            here = db.scoped(gmail.TENANT, gmail.SHOP)
            [draft] = (await desk.page(gmail.SHOP, OWNER)).drafts
            action = await Records(here).get_action(draft.id)
            edited = await desk.edit(gmail.SHOP, draft.id, "Hello, my own better words.", OWNER)
            assert edited.new_id is not None
            edited_action = await Records(here).get_action(edited.new_id)
            rows = await AuditRows(db.scoped(gmail.TENANT)).all_rows()
            audits = [r for r in rows if r.action.startswith("email.")]
            return (email_id, before, listed, next_door, member, link, written, draft, action, edited_action,
                    audits)  # fmt: skip

    (email_id, before, listed, next_door, member, link, written, draft, action, edited, audits) = run(body())
    assert (before, next_door) == ([], [])
    [email] = listed
    assert (email.message_id, email.sender, email.subject, email.mailbox) == (
        email_id,
        gmail.CUSTOMER,
        "Order help",
        gmail.MAILBOX,
    )
    assert member == (DraftVerdict.NOT_ALLOWED.value, None)
    assert link == (DraftVerdict.BAD_BODY.value, "email.link_not_allowed")
    assert written == (DraftVerdict.WRITTEN.value, None)
    assert action is not None
    assert action.run_id is None
    assert action.tainted  # a model wrote these words
    assert action.payload == {"body": WORDS, "to": gmail.CUSTOMER, "written_by": ADMIN.actor, "via": "chat"}
    assert (draft.via, draft.written_by, draft.tainted) == ("chat", ADMIN.actor, True)
    assert edited is not None
    assert edited.tainted
    assert (edited.payload["via"], edited.payload["written_by"], edited.payload["edited_by"]) == (
        "chat",
        ADMIN.actor,
        OWNER.actor,
    )
    chat_written = [r for r in audits if r.action == "email.reply_written"]
    assert {(r.reason_code, r.details.get("via")) for r in chat_written} == {
        ("email_draft.not_allowed", "chat"),
        ("email_draft.bad_body", "chat"),
        ("email_draft.written", "chat"),
    }
    for entry in audits:
        assert gmail.CUSTOMER not in str(entry.details)
        assert "ships today" not in str(entry.details)


def test_a_persons_own_reply_is_still_neither_tainted_nor_via_the_chat(test_db: ScratchDb) -> None:
    async def body() -> Any:
        async with open_db(test_db.app_url) as db:
            await gmail._reader(db)
            email_id = await gmail._email(db)
            assert await gmail._sender(db)
            desk = _desk(db, gmail.NOW)
            written = await desk.write(gmail.SHOP, email_id, WORDS, ADMIN)
            assert written.new_id is not None
            return await Records(db.scoped(gmail.TENANT, gmail.SHOP)).get_action(written.new_id)

    action = run(body())
    assert action is not None
    assert not action.tainted
    assert "via" not in action.payload
