"""Approve and send, on a real database (migration 0048, ADR-SEC-002, ADR-045 slice E5).

- Each email keeps its own Message-ID (to its shape) so a reply can thread.
- A sender is kept only beside a live reader (a foreign key to its mailbox), sealed as ``oauth_sender``.
- A send is born approved and moves only approved -> sending -> sent | failed | maybe, and
  maybe -> sent | failed; at most one in flight per thread; ``reached`` exactly when finished or maybe.
- The whole approval through ``EmailSending``: the proposal approved, the send written and moved, the
  provider asked once, the proposal finished, each step audited by reference; a maybe settled by the
  reader; a second approval refused; the caps counted; the walls held; everything erased with the
  workspace.

The provider is a stand-in (no network). Every address is example.com/example.org and made up here.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway import FixedNames, KnownNames
from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.policy.email_send import EmailSending, SendCode, SendPlan
from agentzaaheen.core.sdk import Action, ActionLevel, DataClass, RunRecord
from agentzaaheen.core.sdk.email_send import SendAnswer
from agentzaaheen.core.store import AuditRows, Connections, Database, Records, SealedRow, SlotKey
from agentzaaheen.core.store.db import Connection
from agentzaaheen.core.store.email import EmailMessages, start_in
from agentzaaheen.core.store.email_sends import EmailSenders, EmailSends
from tests.fixtures.principals import ADMIN, OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_email_store import draft, message
from tests.unit.test_policy_email_send import READ, _Hello, _Provider, _Reads, _Sender

TENANT = UUID("00000000-0000-4000-8000-0000000052a1")
SHOP = UUID("00000000-0000-4000-8000-0000000052b1")
NEXT_DOOR = UUID("00000000-0000-4000-8000-0000000052b2")
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
CUSTOMER = "customer@example.com"  # the stored email's sender (``message`` in test_email_store)
MAILBOX = "support@example.com"
BODY = "Hello,\nthanks for writing. We are on it."
NAMES = FixedNames(KnownNames.of(["Zorblax Quentaro"], lambda text: text.encode()))
SIGNED: dict[str, object] = {"id": "signed"}


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, NEXT_DOOR))


def sealed(name: str, workspace: UUID = SHOP) -> SealedRow:
    slot = SlotKey(TENANT, workspace, "gmail", name, "production")
    return SealedRow(slot, 1, "test-key", b"w" * 60, b"c" * 40, None, "read_only")


async def _reader(db: Database, workspace: UUID = SHOP) -> None:
    here = db.scoped(TENANT, workspace)

    async def mailbox(conn: Connection) -> None:
        await start_in(conn, here, "gmail", address=MAILBOX, since=NOW - timedelta(days=1), history_id="1")

    await Connections(here).connect_sealed(
        "gmail", key=sealed("oauth_reader", workspace), more_keys=(sealed("oauth_client_secret", workspace),),
        settings={"client_id": "client-id"}, probe_codes=["oauth.scopes_exact"], probed_at=NOW,
        by=OWNER.actor, at=NOW, audit=Ledger(db, TENANT).chained(draft("email.connected")), then=mailbox,
    )  # fmt: skip


SENDER_ID = "5" * 12 + "-" + "s" * 32 + ".apps.example"  # the sender's own app (ADR-SEC-002 amendment c)


async def _sender(db: Database, workspace: UUID = SHOP) -> bool:
    return await EmailSenders(db.scoped(TENANT, workspace)).connect(
        "gmail", address=MAILBOX, sealed=sealed("oauth_sender", workspace), by=OWNER.actor, at=NOW,
        audit=Ledger(db, TENANT).chained(draft("email.sender_connected")), client_id=SENDER_ID,
        more_keys=(sealed("oauth_sender_secret", workspace),),
    )  # fmt: skip


async def _email(
    db: Database, message_id: str = "m1", thread: str = "t1", *, subject: str = "Order help"
) -> UUID:
    here = db.scoped(TENANT, SHOP)
    email = message(message_id, NOW - timedelta(hours=2), thread_id=thread, subject=subject,
                    internet_message_id=f"<{message_id}@mail.example.com>")  # fmt: skip
    await EmailMessages(here).save_poll(
        "gmail", [email], history_id="2", code="email.read_ok", at=NOW, audit=None
    )
    async with here.connection() as conn:
        found = await conn.fetchval(
            "SELECT id FROM agentzaaheen.email_messages WHERE provider_message_id = $1", message_id
        )
    assert isinstance(found, UUID)
    return found


async def _draft(db: Database, email_id: UUID, *, key: str = "draft-1") -> UUID:
    records = Records(db.scoped(TENANT, SHOP))
    run_id = uuid4()
    await records.add_run(RunRecord(
        id=run_id, tenant_id=TENANT, project_id=SHOP, agent=str(uuid4()), agent_version="1.0.0",
        prompt_hash="0" * 64, data_class_max=DataClass.CUSTOMER_PII, trust="untrusted", steps=1, tokens_in=1,
        tokens_out=1, cost_minor_units=0, started_at=NOW - timedelta(hours=1), duration_ms=1, outcome="ok",
    ))  # fmt: skip
    action = Action(
        tenant_id=TENANT, project_id=SHOP, run_id=run_id, tool="email.draft", level=ActionLevel.DRAFT,
        payload={"body": BODY, "to": CUSTOMER}, target_kind="email_thread", target_ref=str(email_id),
        data_classes=(DataClass.CUSTOMER_PII,), leak_check_passed=True, idempotency_key=key, tainted=True,
    )  # fmt: skip
    assert await records.add_action(action)
    return action.id


class _World:
    def __init__(self, db: Database) -> None:
        self.provider, self.reads, self.sender = _Provider(), _Reads(), _Sender()
        self.slots = {"oauth_reader": "fake-refresh-reader", "oauth_client_secret": "fake-client-" + "z" * 20,
                      "oauth_sender": "fake-refresh-sender",
                      "oauth_sender_secret": "fake-sender-secret-" + "q" * 16}  # fmt: skip
        plan = SendPlan("gmail", "google", frozenset({READ}), self.provider, self.reads, self.sender)

        async def opener(slot: SlotKey) -> SecretStr | None:
            return SecretStr(self.slots[slot.name])

        self.sending = EmailSending(
            db, TENANT, plans={"gmail": plan}.get, passkeys=_Hello(), names=NAMES, opener=opener, sealer=None,
            clock=lambda: NOW,
        )  # fmt: skip


async def _ready(db: Database) -> tuple[_World, UUID]:
    world, action_id, _email_id = await _ready_on(db)
    return world, action_id


async def _ready_on(db: Database) -> tuple[_World, UUID, UUID]:
    await _reader(db)
    assert await _sender(db)
    email_id = await _email(db)
    return _World(db), await _draft(db, email_id), email_id


async def _send_row(db: Database, action_id: UUID) -> asyncpg.Record | None:
    async with db.scoped(TENANT, SHOP).connection() as conn:
        return await conn.fetchrow("SELECT * FROM agentzaaheen.email_sends WHERE action_id = $1", action_id)


async def _status(db: Database, action_id: UUID) -> tuple[str, str | None]:
    action = await Records(db.scoped(TENANT, SHOP)).get_action(action_id)
    assert action is not None
    return action.status.value, action.outcome


async def _audited(db: Database) -> list[str]:
    return [r.action for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action.startswith("email.")]


# ---- the original's Message-ID -------------------------------------------------------------------------


def test_each_email_keeps_its_own_message_id(test_db: ScratchDb) -> None:
    async def body() -> str | None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            email_id = await _email(db)
            target = await EmailSends(db.scoped(TENANT, SHOP)).target(email_id)
            assert target is not None
            return target.internet_message_id

    assert run(body()) == "<m1@mail.example.com>"


@pytest.mark.parametrize("value", ["no-brackets@x.example", "<a b@x.example>", "<a<b@x.example>"])
def test_the_database_keeps_a_message_id_to_its_shape(test_db: ScratchDb, value: str) -> None:
    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            async with open_db(test_db.app_url) as db:
                await _reader(db)
            await conn.execute(
                "INSERT INTO agentzaaheen.email_messages (id, tenant_id, project_id, connector, "
                "provider_message_id, provider_thread_id, received_at, fetched_at, sender, subject, body, "
                "body_cut, body_expires_at, attachments, spf, dkim, dmarc, internet_message_id)"
                " VALUES (gen_random_uuid(), $1, $2, 'gmail', 'odd1', 't1', $3::timestamptz, $3,"
                " 'a@example.com', 's', 'b', false, $3::timestamptz + interval '30 days', '[]'::jsonb,"
                " 'pass', 'pass', 'pass', $4)",
                TENANT, SHOP, NOW, value,
            )  # fmt: skip
        finally:
            await conn.close()

    with pytest.raises(asyncpg.CheckViolationError):
        run(body())


# ---- the sender connection ------------------------------------------------------------------------------


def test_a_sender_is_kept_beside_a_live_reader_with_its_token_and_audit(test_db: ScratchDb) -> None:
    async def body() -> tuple[bool, str | None, int, list[str], tuple[str | None, str | None]]:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            kept = await _sender(db)
            row = await EmailSenders(db.scoped(TENANT, SHOP)).get("gmail")
            async with db.scoped(TENANT, SHOP).connection() as conn:
                tokens = await conn.fetchval(
                    "SELECT count(*) FROM agentzaaheen.sealed_secrets"
                    " WHERE name IN ('oauth_sender', 'oauth_sender_secret')"
                )
            app = (None, None) if row is None else (row.client_id, row.tenant)
            return kept, None if row is None else row.status, int(tokens), await _audited(db), app

    kept, status, tokens, audited, app = run(body())
    assert (kept, status, tokens) == (True, "live", 2)  # its token and its own app's secret
    assert app == (SENDER_ID, None)  # its own app's client id kept (0068); no directory for Google
    assert "email.sender_connected" in audited


def test_no_sender_without_a_live_reader_and_never_without_its_mailbox(test_db: ScratchDb) -> None:
    async def body() -> bool:
        async with open_db(test_db.app_url) as db:
            return await _sender(db)

    assert run(body()) is False

    async def raw() -> None:
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            await conn.execute(
                "INSERT INTO agentzaaheen.email_senders (tenant_id, project_id, connector, address, status,"
                " connected_by, connected_at, changed_by, changed_at) VALUES ($1, $2, 'gmail', "
                "'a@example.com', 'live', 'user:x', $3, 'user:x', $3)",
                TENANT, SHOP, NOW,
            )  # fmt: skip
        finally:
            await conn.close()

    with pytest.raises(asyncpg.ForeignKeyViolationError):
        run(raw())


def test_disconnecting_the_reader_stops_its_sender_and_deletes_its_token(test_db: ScratchDb) -> None:
    async def body() -> tuple[str | None, int]:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            await _sender(db)
            here = db.scoped(TENANT, SHOP)
            slots = [
                SlotKey(TENANT, SHOP, "gmail", n, "production") for n in ("oauth_reader", "oauth_sender")
            ]

            async def stop(conn: Connection) -> None:
                from agentzaaheen.core.store.email_sends import stop_sender_in  # noqa: PLC0415

                await stop_sender_in(
                    conn, here, "gmail", "disconnected", by=OWNER.actor, at=NOW, code="email.x"
                )

            await Connections(here).change(
                "gmail", "disconnected", slots=slots, by=OWNER.actor, at=NOW,
                audit=Ledger(db, TENANT).chained(draft("connections.disconnect")), then=stop,
            )  # fmt: skip
            row = await EmailSenders(here).get("gmail")
            async with here.connection() as conn:
                left = await conn.fetchval(
                    "SELECT count(*) FROM agentzaaheen.sealed_secrets WHERE name = 'oauth_sender'"
                )
            return None if row is None else row.status, int(left)

    assert run(body()) == ("disconnected", 0)


# ---- the whole approval ------------------------------------------------------------------------------------


def test_an_approved_reply_is_sent_once_and_every_step_is_written_down(test_db: ScratchDb) -> None:
    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            world, action_id = await _ready(db)
            outcome = await world.sending.send(SHOP, action_id, SIGNED, principal=OWNER)
            again = await world.sending.send(SHOP, action_id, SIGNED, principal=OWNER)
            row = await _send_row(db, action_id)
            assert row is not None
            return (outcome.code, again.code, len(world.sender.sent), row["state"], row["reached"],
                    row["provider_ref"], await _status(db, action_id), await _audited(db))  # fmt: skip

    code, again, sends, state, reached, ref, status, audited = run(body())
    assert (code, again, sends) == (SendCode.SENT, SendCode.ALREADY_DECIDED, 1)
    assert (state, reached, ref) == ("sent", "yes", "sent-1")
    assert status == ("sent", "email.sent")
    assert audited.count("email.send_approved") == 1
    assert audited.count("email.sent") == 1
    assert "email.send_refused" in audited


def test_a_maybe_stays_open_until_the_reader_finds_it_in_the_thread(test_db: ScratchDb) -> None:
    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            world, action_id = await _ready(db)
            world.sender.answer = SendAnswer("maybe", "maybe", "email.no_answer")
            outcome = await world.sending.send(SHOP, action_id, SIGNED, principal=OWNER)
            before = await _status(db, action_id)
            world.reads.found = True
            world.sending._clock = lambda: NOW + timedelta(minutes=5)  # the next poll
            settled = await world.sending.after_read(SHOP, "gmail", SecretStr("fake-access-reader"))
            row = await _send_row(db, action_id)
            assert row is not None
            return outcome.code, before, settled, row["state"], row["reached"], await _status(db, action_id)

    code, before, settled, state, reached, after = run(body())
    assert code is SendCode.NO_ANSWER
    assert before == ("approved", None)  # not approvable again, not finished
    assert (settled, state, reached) == (1, "sent", "yes")
    assert after == ("sent", "email.found_in_thread")


def test_a_second_reply_on_a_busy_thread_waits_and_a_recipient_gets_three_a_day(test_db: ScratchDb) -> None:
    async def body() -> list[SendCode]:
        async with open_db(test_db.app_url) as db:
            world, first, email_id = await _ready_on(db)
            world.sender.answer = SendAnswer("maybe", "maybe", "email.no_answer")
            codes = [(await world.sending.send(SHOP, first, SIGNED, principal=OWNER)).code]
            other = await _draft(db, email_id, key="draft-2")
            codes.append((await world.sending.send(SHOP, other, SIGNED, principal=OWNER)).code)
            world.sender.answer = SendAnswer("sent", "yes", "email.sent", "sent-2")
            for n in range(3):
                email_id = await _email(db, f"r{n}", thread=f"thread-{n}")
                action = await _draft(db, email_id, key=f"draft-r{n}")
                # an owner: these emails are not classified yet, so only an owner may answer them
                codes.append((await world.sending.send(SHOP, action, SIGNED, principal=OWNER)).code)
            return codes

    codes = run(body())
    assert codes[0] is SendCode.NO_ANSWER
    assert codes[1] is SendCode.THREAD_BUSY  # one in flight per thread: the maybe holds it
    assert codes[2:4] == [SendCode.SENT, SendCode.SENT]
    assert codes[4] is SendCode.RECIPIENT_CAP  # the maybe and two sent: three to this customer today


@pytest.mark.parametrize(("mail_class", "code"), [("L2", SendCode.SENT), ("L4", SendCode.SEVERE_OWNER_ONLY)])
def test_an_admin_sends_by_the_class_triage_gave_the_email(
    test_db: ScratchDb, mail_class: str, code: SendCode
) -> None:
    async def body() -> SendCode:
        async with open_db(test_db.app_url) as db:
            world, action_id, email_id = await _ready_on(db)
            async with db.scoped(TENANT, SHOP).connection() as conn:  # the class triage gave it (m0042)
                await conn.execute(
                    "INSERT INTO agentzaaheen.email_classifications (id, tenant_id, project_id, message_id,"
                    " class, category, rule_ids, model, model_outcome, confidence, classified_at)"
                    " VALUES (gen_random_uuid(), $1, $2, $3, $4, 'how_to', '{}', 'rules-only',"
                    " 'triage.rules_only', NULL, $5)",
                    TENANT,
                    SHOP,
                    email_id,
                    mail_class,
                    NOW,
                )
            world.sender.answer = SendAnswer("sent", "yes", "email.sent", "sent-1")
            return (await world.sending.send(SHOP, action_id, SIGNED, principal=ADMIN)).code

    assert run(body()) is code


# ---- the database's own rules ----------------------------------------------------------------------------


async def _raw_send(
    url: str, action_id: UUID, email_id: UUID, *, state: str = "approved", thread: str = "t1"
) -> None:
    conn = await connect_as(url, TENANT, SHOP)
    try:
        await conn.execute(
            "INSERT INTO agentzaaheen.email_sends (tenant_id, project_id, action_id, connector, email_id, "
            "thread_ref, recipient_hash, content_hash, approved_by, approved_at, state) VALUES ($1, $2, $3, "
            "'gmail', $4, $5, $6, $6, $7, $8, $9)",
            TENANT, SHOP, action_id, email_id, thread, "a" * 64, OWNER.user_id, NOW, state,
        )  # fmt: skip
    finally:
        await conn.close()


async def _raw_move(url: str, action_id: UUID, sql: str, *args: object) -> None:
    conn = await connect_as(url, TENANT, SHOP)
    try:
        statement = f"UPDATE agentzaaheen.email_sends SET {sql} WHERE action_id = $1"  # noqa: S608  # fixed test text
        await conn.execute(statement, action_id, *args)
    finally:
        await conn.close()


async def _two_drafts(url: str) -> tuple[UUID, UUID, UUID]:
    async with open_db(url) as db:
        await _reader(db)
        email_id = await _email(db)
        return email_id, await _draft(db, email_id), await _draft(db, email_id, key="draft-2")


def test_a_send_is_born_approved_and_moves_only_forward(test_db: ScratchDb) -> None:
    email_id, first, _second = run(_two_drafts(test_db.app_url))
    with pytest.raises(asyncpg.CheckViolationError):
        run(_raw_send(test_db.app_url, first, email_id, state="sent"))
    run(_raw_send(test_db.app_url, first, email_id))
    with pytest.raises(asyncpg.CheckViolationError):  # approved -> sent skips sending
        run(
            _raw_move(
                test_db.app_url,
                first,
                "state = 'sent', reached = 'yes', code = 'email.sent', finished_at = $2",
                NOW,
            )
        )
    run(_raw_move(test_db.app_url, first, "state = 'sending', sending_at = $2", NOW))
    with pytest.raises(asyncpg.CheckViolationError):  # a finished send says whether it reached them
        run(
            _raw_move(
                test_db.app_url, first, "state = 'failed', code = 'email.not_sent', finished_at = $2", NOW
            )
        )
    run(
        _raw_move(
            test_db.app_url,
            first,
            "state = 'sent', reached = 'yes', code = 'email.sent', finished_at = $2",
            NOW,
        )
    )
    with pytest.raises(asyncpg.CheckViolationError):  # sent is final: never sent twice
        run(_raw_move(test_db.app_url, first, "state = 'sending'"))


def test_one_send_in_flight_per_thread(test_db: ScratchDb) -> None:
    email_id, first, second = run(_two_drafts(test_db.app_url))
    run(_raw_send(test_db.app_url, first, email_id))
    with pytest.raises(asyncpg.UniqueViolationError):
        run(_raw_send(test_db.app_url, second, email_id))
    run(_raw_send(test_db.app_url, second, email_id, thread="t2"))  # another thread may go


def test_the_app_may_not_delete_a_send_or_change_what_was_approved(test_db: ScratchDb) -> None:
    email_id, first, _second = run(_two_drafts(test_db.app_url))
    run(_raw_send(test_db.app_url, first, email_id))
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(_raw_move(test_db.app_url, first, "content_hash = $2", "b" * 64))

    async def delete() -> None:
        conn = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            await conn.execute("DELETE FROM agentzaaheen.email_sends WHERE action_id = $1", first)
        finally:
            await conn.close()

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        run(delete())


def test_another_workspace_sees_no_sender_and_no_send(test_db: ScratchDb) -> None:
    async def body() -> tuple[Any, ...]:
        async with open_db(test_db.app_url) as db:
            world, action_id = await _ready(db)
            await world.sending.send(SHOP, action_id, SIGNED, principal=OWNER)
            next_door = db.scoped(TENANT, NEXT_DOOR)
            return await EmailSenders(next_door).listed(), await EmailSends(next_door).recent()

    assert run(body()) == ([], [])
