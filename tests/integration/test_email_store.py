"""Connected mailboxes and their emails against the real database (migration 0039, ADR-045 slice E1).

The walls keep a mailbox and its emails in their workspace and tenant; the
database keeps every email ``customer-pii`` and ``untrusted``, its body at most
100 KB and for exactly 30 days, attachment facts small, verdicts from a fixed
list, one row per provider message; a blanked body never comes back and the app
may change nothing else nor delete anything. An OAuth connect seals both tokens,
the connection, the mailbox and the audit entry in one transaction; the reader's
store stops a connection (and deletes its tokens) with its audit entry.
Every address is example.com; every token is made up.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import AttemptLimiter, AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.policy.access import Channel
from agentzaaheen.core.policy.email_connect import OAuthControl, OAuthPlan, OAuthStates, OAuthVerdict
from agentzaaheen.core.runner.email_poll import StoreMail
from agentzaaheen.core.sdk.email import Attachment, MailMessage, ScopeVerdict
from agentzaaheen.core.store import (
    Connections,
    Database,
    SealedRow,
    SealedSecrets,
    SlotKey,
    StateChange,
    WorkspaceLifecycle,
)
from agentzaaheen.core.store.db import Connection
from agentzaaheen.core.store.email import AllEmail, EmailMessages, Mailboxes, start_in
from tests.fixtures.principals import OWNER as PERSON
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.unit.test_policy_email_connect import CLIENT_ID, SPEC, _Gmail, _Google, _Hello, _Sealer, grant
from tests.unit.test_policy_email_connect import SECRET as POLICY_SECRET

TENANT = UUID("00000000-0000-4000-8000-0000000047a1")
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000047a2")
PROJECT = UUID("00000000-0000-4000-8000-0000000047b1")
OTHER_WORKSPACE = UUID("00000000-0000-4000-8000-0000000047b2")
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
OWNER = "user:0f0f0f0f-0000-4000-8000-000000000001"
CODES = ["oauth.scopes_exact", "probe.read.passed"]


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT, OTHER_WORKSPACE))
    run(add_workspaces(test_db.app_url, OTHER_TENANT, PROJECT))


def message(message_id: str = "m1", received: datetime = NOW, **changes: object) -> MailMessage:
    fields: dict[str, object] = {
        "message_id": message_id,
        "thread_id": "t1",
        "received_at": received,
        "sender": "customer@example.com",
        "subject": "Order help",
        "body": "Hello there.",
        "spf": "pass",
        "dkim": "pass",
        "dmarc": "fail",
        "attachments": (Attachment(name="invoice.pdf", mime_type="application/pdf", size=2048),),
        "list_id": "<news.example.com>",
    }
    fields.update(changes)
    return MailMessage.model_validate(fields)


def draft(action: str = "email.read_batch", at: datetime = NOW) -> AuditDraft:
    return AuditDraft(at=at, actor="system:email-reader", action=action, outcome=AuditOutcome.INFO,
                      reason_code="email.read_ok", correlation_id=uuid4(), project_id=PROJECT,
                      target_ref="connector:gmail", details={"read": 1})  # fmt: skip


def sealed(name: str) -> SealedRow:
    slot = SlotKey(TENANT, PROJECT, "gmail", name, "production")
    return SealedRow(slot, 1, "k1", b"w" * 60, b"c" * 40, NOW + timedelta(days=365), "read_only")


async def _connect(db: Database) -> None:
    here = db.scoped(TENANT, PROJECT)

    async def mailbox(conn: Connection) -> None:
        await start_in(conn, here, "gmail", address="support@example.com", since=NOW, history_id="100")

    await Connections(here).connect_sealed(
        "gmail", key=sealed("oauth_reader"), more_keys=(sealed("oauth_client_secret"),),
        settings={"client_id": "client-id"}, probe_codes=CODES, probed_at=NOW, by=OWNER, at=NOW,
        audit=Ledger(db, TENANT).chained(draft("email.connected")), then=mailbox,
    )  # fmt: skip


async def _raw(url: str, sql: str, *args: object, workspace: UUID = PROJECT) -> object:
    conn = await connect_as(url, TENANT, workspace)
    try:
        return await conn.fetchval(sql, *args)
    finally:
        await conn.close()


# ---- connect: all of it, or none --------------------------------------------------------------------


def test_an_oauth_connect_seals_both_tokens_with_its_connection_mailbox_and_audit(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            here = db.scoped(TENANT, PROJECT)
            secrets = SealedSecrets(here)
            assert await secrets.get(sealed("oauth_reader").slot) is not None
            assert await secrets.get(sealed("oauth_client_secret").slot) is not None
            row = await Connections(here).get("gmail")
            assert row is not None
            assert (row.status, row.settings) == ("live", {"client_id": "client-id"})
            box = await Mailboxes(here).get("gmail")
            assert box is not None
            assert (box.address, box.since, box.history_id, box.refresh_failures) == (
                "support@example.com", NOW, "100", 0,
            )  # fmt: skip
            assert (await Ledger(db, TENANT).verify()).ok

    run(body())


def test_a_failure_in_the_mailbox_step_leaves_nothing_behind(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            here = db.scoped(TENANT, PROJECT)

            async def broken(conn: Connection) -> None:
                await start_in(conn, here, "gmail", address="not an address", since=NOW, history_id="1")

            with pytest.raises(Exception):  # noqa: B017, PT011  # the CHECK refuses it, whatever its class
                await Connections(here).connect_sealed(
                    "gmail", key=sealed("oauth_reader"), more_keys=(sealed("oauth_client_secret"),),
                    settings={}, probe_codes=CODES, probed_at=NOW, by=OWNER, at=NOW,
                    audit=Ledger(db, TENANT).chained(draft("email.connected")), then=broken,
                )  # fmt: skip
            assert await SealedSecrets(here).get(sealed("oauth_reader").slot) is None
            assert await Connections(here).get("gmail") is None

    run(body())


# ---- emails ------------------------------------------------------------------------------------------


def test_a_poll_keeps_each_email_once_moves_the_history_id_and_audits(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            here = db.scoped(TENANT, PROJECT)
            emails = EmailMessages(here)
            audit = Ledger(db, TENANT).chained(draft())
            first = [message("m1"), message("m2")]
            added = await emails.save_poll(
                "gmail", first, history_id="120", code="email.read_ok", at=NOW, audit=audit
            )
            later = NOW + timedelta(minutes=5)
            again = await emails.save_poll(
                "gmail", [message("m1")], history_id=None, code="email.read_ok", at=later, audit=None
            )
            assert (added, again) == (2, 0)
            box = await Mailboxes(here).get("gmail")
            assert box is not None
            assert (box.history_id, box.last_poll_code) == ("120", "email.read_ok")  # None kept it
            assert await emails.read_since("gmail", NOW - timedelta(hours=1)) == 2
            assert await emails.read_since("gmail", NOW + timedelta(hours=1)) == 0
            assert (await Ledger(db, TENANT).verify()).ok

    run(body())
    kept = run(_raw(test_db.admin_url, "SELECT data_class || '/' || trust || '/' || attachments::text"
                    " FROM agentzaaheen.email_messages WHERE provider_message_id = 'm1'"))  # fmt: skip
    assert kept == 'customer-pii/untrusted/[{"name": "invoice.pdf", "size": 2048, "type": "application/pdf"}]'


def test_bodies_are_blanked_after_thirty_days_in_every_workspace_archived_ones_too(
    test_db: ScratchDb,
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            old, fresh = message("old", NOW - timedelta(days=31)), message("new", NOW - timedelta(days=1))
            await EmailMessages(db.scoped(TENANT, PROJECT)).save_poll(
                "gmail", [old, fresh], history_id=None, code="email.read_ok", at=NOW, audit=None
            )
            await EmailMessages(db.scoped(TENANT, OTHER_WORKSPACE)).save_poll(
                "gmail", [message("other", NOW - timedelta(days=40))], history_id=None, code="email.read_ok",
                at=NOW, audit=None,
            )  # fmt: skip
            await WorkspaceLifecycle(db.scoped(TENANT, OTHER_WORKSPACE)).archive(StateChange(OWNER, NOW, NOW))
            assert await AllEmail(db.scoped(TENANT)).blank_expired(NOW) == 2
            assert await AllEmail(db.scoped(TENANT)).blank_expired(NOW) == 0

    run(body())
    kept = (
        "SELECT string_agg(provider_message_id, ',' ORDER BY provider_message_id)"
        " FROM agentzaaheen.email_messages WHERE body IS NOT NULL"
    )
    assert run(_raw(test_db.admin_url, kept)) == "new"


def test_the_senders_name_is_kept_with_the_body_and_blanked_with_it(test_db: ScratchDb) -> None:
    # Migration 0054 (Chairman, 9 Dec 2026): a reply greets its recipient by the name they gave.
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            emails = [
                message("old", NOW - timedelta(days=31), sender_name="Sarah Example"),
                message("new", NOW - timedelta(days=1), sender_name="Omar Example"),
                message("none", NOW),
            ]
            here = EmailMessages(db.scoped(TENANT, PROJECT))
            await here.save_poll("gmail", emails, history_id=None, code="email.read_ok", at=NOW, audit=None)
            assert await here.blank_expired(NOW) == 1

    run(body())
    names = (
        "SELECT string_agg(provider_message_id || '=' || coalesce(sender_name, '-'), ','"
        " ORDER BY provider_message_id) FROM agentzaaheen.email_messages"
    )
    assert run(_raw(test_db.admin_url, names)) == "new=Omar Example,none=-,old=-"
    change = "UPDATE agentzaaheen.email_messages SET sender_name = $1 WHERE provider_message_id = $2"
    for name, which in (("Someone Else", "new"), ("Back Again", "old"), ("Late Name", "none")):
        with pytest.raises(asyncpg.CheckViolationError):  # changed, brought back, or written in later
            run(_raw(test_db.app_url, change, name, which))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE agentzaaheen.email_messages SET body = 'back' WHERE body IS NULL",
        "UPDATE agentzaaheen.email_messages SET subject = 'changed'",
        "UPDATE agentzaaheen.email_messages SET sender = 'x@example.com'",
        "DELETE FROM agentzaaheen.email_messages",
        "DELETE FROM agentzaaheen.email_mailboxes",
        "UPDATE agentzaaheen.email_messages SET data_class = 'internal'",
        "TRUNCATE agentzaaheen.email_messages",
    ],
)
def test_the_app_may_only_add_emails_and_blank_their_bodies(test_db: ScratchDb, statement: str) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await EmailMessages(db.scoped(TENANT, PROJECT)).save_poll(
                "gmail", [message("old", NOW - timedelta(days=31))], history_id=None, code="email.read_ok",
                at=NOW, audit=None,
            )  # fmt: skip
            await EmailMessages(db.scoped(TENANT, PROJECT)).blank_expired(NOW)

    run(body())
    with pytest.raises((asyncpg.InsufficientPrivilegeError, asyncpg.CheckViolationError)):
        run(_raw(test_db.app_url, statement))


_INSERT = """
INSERT INTO agentzaaheen.email_messages (id, tenant_id, project_id, connector, provider_message_id,
    provider_thread_id, received_at, fetched_at, sender, subject, body, body_cut, body_expires_at,
    attachments, spf, dkim, dmarc)
VALUES ($1, $2, $3, 'gmail', $4, 't1', $5, $5, $6, 'Subject', $7, false, $8, $9::jsonb, $10, 'pass', 'pass')
"""


@pytest.mark.parametrize(
    "changes",
    [
        {"expires": NOW + timedelta(days=31)},  # longer than 30 days
        {"body": "x" * (100 * 1024 + 1)},  # over 100 KB
        {"sender": "not an address"},
        {"message_id": "has space"},
        {"spf": "trusted"},
        {"attachments": "{}"},  # not a list
        {"body": None},  # no body and not blanked
    ],
)
def test_the_database_refuses_an_email_that_breaks_a_rule(
    test_db: ScratchDb, changes: dict[str, object]
) -> None:
    values: dict[str, object] = {
        "message_id": "m9",
        "sender": "a@example.com",
        "body": "words",
        "expires": NOW + timedelta(days=30),
        "attachments": "[]",
        "spf": "pass",
    }
    values.update(changes)
    given = [values[name] for name in ("message_id", "sender", "body", "expires", "attachments", "spf")]
    message_id, sender, *rest = given
    with pytest.raises(asyncpg.CheckViolationError):
        run(_raw(test_db.app_url, _INSERT, uuid4(), TENANT, PROJECT, message_id, NOW, sender, *rest))


def test_one_workspaces_mail_is_invisible_from_another(test_db: ScratchDb) -> None:
    async def body() -> tuple[int, int]:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await EmailMessages(db.scoped(TENANT, PROJECT)).save_poll(
                "gmail", [message()], history_id=None, code="email.read_ok", at=NOW, audit=None
            )
            here = await EmailMessages(db.scoped(TENANT, PROJECT)).read_since(
                "gmail", NOW - timedelta(days=1)
            )
            there = await EmailMessages(db.scoped(TENANT, OTHER_WORKSPACE)).read_since(
                "gmail", NOW - timedelta(days=1)
            )
            return here, there

    assert run(body()) == (1, 0)
    assert (
        run(
            _raw(
                test_db.app_url,
                "SELECT count(*) FROM agentzaaheen.email_mailboxes",
                workspace=OTHER_WORKSPACE,
            )
        )
        == 0
    )


# ---- mailboxes -----------------------------------------------------------------------------------------


def test_refused_refreshes_are_counted_and_start_again_after_one_works(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            boxes = Mailboxes(db.scoped(TENANT, PROJECT))
            assert await boxes.refresh_refused("gmail", "email.refresh_refused", at=NOW) == 1
            assert await boxes.refresh_refused("gmail", "email.refresh_refused", at=NOW) == 2
            assert await boxes.refreshed("gmail")
            assert not await boxes.refreshed("gmail")  # already zero
            assert await boxes.polled("gmail", "net.timeout", at=NOW)
            assert await Mailboxes(db.scoped(TENANT, OTHER_WORKSPACE)).refresh_refused(
                "gmail", "email.refresh_refused", at=NOW
            ) == 0  # no mailbox there  # fmt: skip

    run(body())


# ---- the reader's store ----------------------------------------------------------------------------------


def test_the_readers_store_reads_saves_and_stops_behind_each_wall(test_db: ScratchDb) -> None:
    opened: list[SlotKey] = []

    async def opener(slot: SlotKey) -> SecretStr | None:
        opened.append(slot)
        return SecretStr("fake-refresh-" + "r" * 20)

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            store = StoreMail(db.scoped(TENANT), Ledger(db, TENANT), opener, frozenset({"gmail"}))
            [row] = await store.live()
            assert await store.slug(row) == f"w-{PROJECT.hex}"
            assert await store.own_addresses() == {"support@example.com"}  # every workspace's mailboxes
            box = await store.mailbox(row)
            assert box is not None
            assert box.address == "support@example.com"
            assert await store.secret(row, "oauth_reader") is not None
            assert opened == [SlotKey(TENANT, PROJECT, "gmail", "oauth_reader", "production")]
            assert await store.refresh_refused(row, NOW) == 1
            await store.refreshed(row)
            await store.polled(row, "net.timeout", NOW)
            assert await store.save(row, [message()], "130", NOW, 1) == 1
            assert await store.save(row, [], None, NOW, 0) == 0  # nothing read: no audit entry
            assert await store.blank_expired(NOW) == 0
            await store.reconnect_needed(row, NOW, 3)
            stopped = await Connections(db.scoped(TENANT, PROJECT)).get("gmail")
            assert stopped is not None
            assert (stopped.status, stopped.last_read_code) == ("failing", "email.reconnect_needed")
            assert await store.live() == []  # a failing one is not polled
            assert (await Ledger(db, TENANT).verify()).ok

    run(body())


def test_a_widened_grant_stops_the_connection_and_deletes_both_tokens(test_db: ScratchDb) -> None:
    async def opener(_: SlotKey) -> SecretStr | None:
        return None

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            store = StoreMail(db.scoped(TENANT), Ledger(db, TENANT), opener, frozenset({"gmail"}))
            [row] = await store.live()
            await store.widened(row, NOW, ScopeVerdict.EXTRA, True)
            here = db.scoped(TENANT, PROJECT)
            stopped = await Connections(here).get("gmail")
            assert stopped is not None
            assert (stopped.status, stopped.last_read_code) == ("refused_now_writes", "email.scopes_widened")
            assert await SealedSecrets(here).get(sealed("oauth_reader").slot) is None
            assert await SealedSecrets(here).get(sealed("oauth_client_secret").slot) is None
            assert (await Ledger(db, TENANT).verify()).ok

    run(body())


def test_the_policy_connects_counts_and_disconnects_against_the_real_database(test_db: ScratchDb) -> None:
    google = _Google(grant())

    async def opener(_: SlotKey) -> SecretStr | None:
        return SecretStr("fake-refresh-" + "r" * 20)

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            plan = OAuthPlan("gmail", SPEC, google, _Gmail())
            control = OAuthControl(
                db,
                TENANT,
                PROJECT,
                project="shop",
                plans={"gmail": plan}.get,
                states=OAuthStates(),
                limiter=AttemptLimiter(),
                sealer=_Sealer(),
                passkeys=_Hello(),
                opener=opener,
            )
            dash = Channel.DASHBOARD
            started = await control.start(
                "gmail", CLIENT_ID, POLICY_SECRET, {"id": "c"}, principal=PERSON, channel=dash, now=NOW,
                redirect_uri="http://localhost/cb", binding="b",
            )  # fmt: skip
            assert started.verdict is OAuthVerdict.STARTED
            state = str(google.urls[0]["state"])
            back = NOW + timedelta(minutes=1)
            code = SecretStr("fake-code-1")
            done = await control.finish(
                state, code, None, principal=PERSON, channel=dash, now=back, binding="b"
            )
            assert done.verdict is OAuthVerdict.DONE
            rows = await Connections(db.scoped(TENANT, PROJECT)).list_for_workspace()
            status = await control.mail_status(rows, NOW - timedelta(days=1))
            assert status["gmail"].address == "support@example.com"
            assert status["gmail"].read_since == 0
            taken = await control.disconnect("gmail", principal=PERSON, channel=dash, now=back)
            assert taken.verdict is OAuthVerdict.DONE
            assert await SealedSecrets(db.scoped(TENANT, PROJECT)).get(sealed("oauth_reader").slot) is None
            assert (await Ledger(db, TENANT).verify()).ok

    run(body())


def test_the_reader_lists_only_its_own_connectors(test_db: ScratchDb) -> None:
    async def opener(_: SlotKey) -> SecretStr | None:
        return None

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            store = StoreMail(db.scoped(TENANT), Ledger(db, TENANT), opener, frozenset({"outlook"}))
            assert await store.live() == []

    run(body())
