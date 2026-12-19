"""Replying from an Outlook connection's shared mailbox on a real database (0066, ADR-SEC-002 amendment b).

- A sender remembers whether it was added with "Also reply from shared mailboxes" (``shared_send``); one
  added before (or again without the tick) never did.
- The whole approval through ``EmailSending``: an email read from a listed shared mailbox is answered from
  that mailbox (the stored one, never the draft's), the passkey signs it, each step is audited by
  reference only; once the owner removes the mailbox from the list, a reply to its email is refused and
  nothing is sent.
- The draft page reads which mailbox an email came to.

The provider is a stand-in (no network). Every address is example.com/example.org and made up here.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.email_needs_you import EmailNeedsYouDesk
from agentzaaheen.core.llm_gateway import FixedNames, KnownNames
from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.policy.email_send import EmailSending, SendCode, SendPlan
from agentzaaheen.core.policy.email_shared import mailbox_ref
from agentzaaheen.core.sdk import Action, ActionLevel, DataClass, RunRecord
from agentzaaheen.core.sdk.email_send import content_hash, send_purpose
from agentzaaheen.core.store import AuditRows, Connections, Database, Records, SealedRow, SlotKey
from agentzaaheen.core.store.db import Connection
from agentzaaheen.core.store.email import EmailMessages, Mailboxes, start_in
from agentzaaheen.core.store.email_sends import EmailSenders
from agentzaaheen.core.store.email_triage import EmailTriageRows
from tests.fixtures.principals import OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_email_store import draft, message
from tests.integration.test_email_triage_store import classified
from tests.unit.test_policy_email_send import _Hello, _Provider, _Reads, _Sender, grant

TENANT = UUID("00000000-0000-4000-8000-0000000066a1")
SHOP = UUID("00000000-0000-4000-8000-0000000066b1")
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
CUSTOMER = "customer@example.com"  # the stored email's sender (``message`` in test_email_store)
MAILBOX = "team@example.com"
HELP = "help@example.com"
BODY = "Hello,\nthanks for writing. We are on it."
NAMES = FixedNames(KnownNames.of(["Zorblax Quentaro"], lambda text: text.encode()))
SIGNED: dict[str, object] = {"id": "signed"}
READER = frozenset({"Mail.Read", "User.Read", "offline_access"})
SHARED_SENDER = frozenset({"Mail.Send", "User.Read", "offline_access", "Mail.Send.Shared"})


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP))


def sealed(name: str) -> SealedRow:
    return SealedRow(
        SlotKey(TENANT, SHOP, "outlook", name, "production"),
        1,
        "test-key",
        b"w" * 60,
        b"c" * 40,
        None,
        "read_only",
    )


async def _reader(db: Database) -> None:
    here = db.scoped(TENANT, SHOP)

    async def mailbox(conn: Connection) -> None:
        await start_in(
            conn,
            here,
            "outlook",
            address=MAILBOX,
            since=NOW - timedelta(days=1),
            history_id=None,
            shared_read=True,
        )

    await Connections(here).connect_sealed(
        "outlook",
        key=sealed("oauth_reader"),
        more_keys=(sealed("oauth_client_secret"),),
        settings={"client_id": "client-id", "tenant": "common"},
        probe_codes=["oauth.scopes_exact"],
        probed_at=NOW,
        by=OWNER.actor,
        at=NOW,
        audit=Ledger(db, TENANT).chained(draft("email.connected")),
        then=mailbox,
    )
    async with here.write("a listed shared mailbox") as conn:
        await conn.execute(
            "INSERT INTO agentzaaheen.email_shared_mailboxes (tenant_id, project_id, connector, address,"
            " since, added_by, added_at) VALUES ($1, $2, 'outlook', $3, $4, $5, $4)",
            TENANT,
            SHOP,
            HELP,
            NOW - timedelta(days=1),
            OWNER.actor,
        )


async def _sender(db: Database, *, shared_send: bool) -> bool:
    return await EmailSenders(db.scoped(TENANT, SHOP)).connect(
        "outlook",
        address=MAILBOX,
        sealed=sealed("oauth_sender"),
        more_keys=(sealed("oauth_sender_secret"),),
        client_id="0000bbbb-22cc-4dd3-8ee4-ffffff555555",  # the sender's own app (made up)
        tenant="common",
        by=OWNER.actor,
        at=NOW,
        audit=Ledger(db, TENANT).chained(draft("email.sender_connected")),
        shared_send=shared_send,
    )


async def _shared_email(db: Database) -> UUID:
    here = db.scoped(TENANT, SHOP)
    email = message("AAMkShared1", NOW - timedelta(hours=2), thread_id="AAQkThread1", subject="Order help")
    await EmailMessages(here).save_shared_poll(
        "outlook", HELP, [email], cursor="delta:h", code="email.read_ok", at=NOW, audit=None
    )
    async with here.connection() as conn:
        found = await conn.fetchval(
            "SELECT id FROM agentzaaheen.email_messages WHERE provider_message_id = $1", "AAMkShared1"
        )
    assert isinstance(found, UUID)
    return found


async def _draft(db: Database, email_id: UUID, key: str = "draft-1") -> UUID:
    records = Records(db.scoped(TENANT, SHOP))
    run_id = uuid4()
    await records.add_run(
        RunRecord(
            id=run_id,
            tenant_id=TENANT,
            project_id=SHOP,
            agent=str(uuid4()),
            agent_version="1.0.0",
            prompt_hash="0" * 64,
            data_class_max=DataClass.CUSTOMER_PII,
            trust="untrusted",
            steps=1,
            tokens_in=1,
            tokens_out=1,
            cost_minor_units=0,
            started_at=NOW - timedelta(hours=1),
            duration_ms=1,
            outcome="ok",
        )
    )
    action = Action(  # the draft names another sender: it is never read
        tenant_id=TENANT,
        project_id=SHOP,
        run_id=run_id,
        tool="email.draft",
        level=ActionLevel.DRAFT,
        payload={"body": BODY, "to": CUSTOMER, "from": "other@example.com"},
        target_kind="email_thread",
        target_ref=str(email_id),
        data_classes=(DataClass.CUSTOMER_PII,),
        leak_check_passed=True,
        idempotency_key=key,
        tainted=True,
    )
    assert await records.add_action(action)
    return action.id


class _World:
    def __init__(self, db: Database) -> None:
        self.provider, self.reads, self.sender, self.hello = _Provider(), _Reads(), _Sender(), _Hello(NOW)
        self.provider.answers["fake-refresh-reader"] = grant(READER | {"Mail.Read.Shared"})
        self.provider.answers["fake-refresh-sender"] = grant(SHARED_SENDER)
        self.slots = {
            "oauth_reader": "fake-refresh-reader",
            "oauth_client_secret": "fake-client-" + "z" * 20,
            "oauth_sender": "fake-refresh-sender",
            "oauth_sender_secret": "fake-sender-secret-" + "q" * 16,
        }
        plan = SendPlan(
            "outlook",
            "microsoft",
            READER,
            self.provider,
            self.reads,
            self.sender,
            shared_scopes=frozenset({"Mail.Read.Shared"}),
        )

        async def opener(slot: SlotKey) -> SecretStr | None:
            return SecretStr(self.slots[slot.name])

        self.sending = EmailSending(
            db,
            TENANT,
            plans={"outlook": plan}.get,
            passkeys=self.hello,
            names=NAMES,
            opener=opener,
            sealer=None,
            clock=lambda: NOW,
        )


def test_a_sender_remembers_whether_it_may_reply_from_shared_mailboxes(test_db: ScratchDb) -> None:
    async def body() -> tuple[bool, bool, bool]:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            senders = EmailSenders(db.scoped(TENANT, SHOP))
            assert await _sender(db, shared_send=True)
            first = await senders.get("outlook")
            assert await _sender(db, shared_send=False)  # added again without the tick
            again = await senders.get("outlook")
            [listed] = await senders.listed()
            assert first is not None
            assert again is not None
            return first.shared_send, again.shared_send, listed.shared_send

    assert run(body()) == (True, False, False)


def test_a_reply_goes_from_the_shared_mailbox_until_it_is_removed_from_the_list(test_db: ScratchDb) -> None:
    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            assert await _sender(db, shared_send=True)
            email_id = await _shared_email(db)
            action_id = await _draft(db, email_id)
            world = _World(db)
            outcome = await world.sending.send(SHOP, action_id, SIGNED, principal=OWNER)
            assert outcome.code is SendCode.SENT, outcome
            [(_token, reply)] = world.sender.sent
            audits = [
                r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action.startswith("email.")
            ]
            shown = await EmailTriageRows(db.scoped(TENANT, SHOP)).one(email_id)
            # The owner removes the mailbox: a second draft to its email is refused, nothing sent.
            here = db.scoped(TENANT, SHOP)
            async with here.write("removed") as conn:
                await conn.execute("DELETE FROM agentzaaheen.email_shared_mailboxes WHERE address = $1", HELP)
            assert await Mailboxes(here).shared("outlook") == []
            second = await _draft(db, email_id, "draft-2")
            refused = await world.sending.send(SHOP, second, SIGNED, principal=OWNER)
            return outcome.code, reply, world.hello.purposes, action_id, audits, shown, refused.code, world

    code, reply, purposes, action_id, audits, shown, refused, world = run(body())
    assert code is SendCode.SENT
    assert (reply.sender, reply.mailbox) == (MAILBOX, HELP)  # never the draft's "from"
    digest = content_hash(CUSTOMER, "Re: Order help", BODY, "AAQkThread1", HELP)
    assert purposes == [send_purpose(action_id, digest)]
    assert world.reads.mailboxes == [HELP]
    approved = [r for r in audits if r.action == "email.send_approved"]
    assert approved[0].details["mailbox_ref"] == mailbox_ref(HELP)
    assert all(HELP not in str(r.details) and CUSTOMER not in str(r.details) for r in audits)
    assert shown is not None
    assert shown.mailbox == HELP
    assert refused is SendCode.SHARED_NOT_LISTED
    assert len(world.sender.sent) == 1


def test_needs_you_offers_the_reply_flow_only_when_the_shared_mailbox_can_send(test_db: ScratchDb) -> None:
    async def body() -> list[tuple[bool, bool]]:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            email_id = await _shared_email(db)
            here = db.scoped(TENANT, SHOP)
            assert await EmailTriageRows(here).save(classified(email_id, "L4", classified_at=NOW))

            async def opened() -> Database:
                return db

            desk = EmailNeedsYouDesk(opened, TENANT, clock=lambda: NOW)
            seen: list[tuple[bool, bool]] = []
            for shared_send in (False, True):
                assert await _sender(db, shared_send=shared_send)
                [row] = (await desk.page(SHOP, OWNER)).rows
                seen.append((row.shared, row.shared_reply))
            async with here.write("removed") as conn:
                await conn.execute("DELETE FROM agentzaaheen.email_shared_mailboxes WHERE address = $1", HELP)
            [row] = (await desk.page(SHOP, OWNER)).rows
            seen.append((row.shared, row.shared_reply))
            return seen

    assert run(body()) == [(True, False), (True, True), (True, False)]
