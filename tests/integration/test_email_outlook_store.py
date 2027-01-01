"""Outlook mailboxes against the real database (migration 0041, ADR-045 slice E2).

Graph's longer ids (with ``=`` padding) fit and path-like ones are refused;
``sync_cursor`` keeps only a marked state token, moves like the history id, is
cleared by a reconnect, and the app may write it; a rotated refresh token
replaces the old one in its slot, with the refused count restarted, only while
the connection is live, and never brings back a slot a disconnect deleted.
Every address is example.com; every token and id is made up.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.api.fact_standing import Link
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.sdk.email import MailMessage
from agentzaaheen.core.store import Connections, Database, SealedRow, SealedSecrets, SlotKey, WorkspaceRow
from agentzaaheen.core.store.db import Connection
from agentzaaheen.core.store.email import EmailMessages, Mailboxes, start_in
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tools.dashboard_connections import connection_links

TENANT = UUID("00000000-0000-4000-8000-0000000048a1")
PROJECT = UUID("00000000-0000-4000-8000-0000000048b1")
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
OWNER = "user:0f0f0f0f-0000-4000-8000-000000000002"
GRAPH_ID = "AAMkAGI2" + "Tg-_x" * 40 + "AAA="  # 212 characters, padded
THREAD_ID = "AAQkAGI2" + "Qx" * 30 + "="


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT))


def message(message_id: str = GRAPH_ID) -> MailMessage:
    return MailMessage(
        message_id=message_id, thread_id=THREAD_ID, received_at=NOW, sender="customer@example.com",
        subject="Order help", body="Hello there.",
    )  # fmt: skip


def draft(action: str) -> AuditDraft:
    return AuditDraft(
        at=NOW, actor=OWNER, action=action, outcome=AuditOutcome.ALLOW, reason_code="connections.done",
        correlation_id=uuid4(), project_id=PROJECT, target_ref="connector:outlook",
    )  # fmt: skip


def sealed(name: str, ciphertext: bytes = b"c" * 40) -> SealedRow:
    slot = SlotKey(TENANT, PROJECT, "outlook", name, "production")
    return SealedRow(slot, 1, "k1", b"w" * 60, ciphertext, NOW + timedelta(days=365), "read_only")


async def _connect(db: Database, at: datetime = NOW) -> None:
    here = db.scoped(TENANT, PROJECT)

    async def mailbox(conn: Connection) -> None:
        await start_in(conn, here, "outlook", address="support@example.com", since=at, history_id=None)

    await Connections(here).connect_sealed(
        "outlook", key=sealed("oauth_reader"), more_keys=(sealed("oauth_client_secret"),),
        settings={"client_id": "0000aaaa-11bb-4cc2-8dd3-eeeeee444444", "tenant": "common"},
        probe_codes=["oauth.scopes_exact"], probed_at=at, by=OWNER, at=at,
        audit=Ledger(db, TENANT).chained(draft("email.connected")), then=mailbox,
    )  # fmt: skip


async def _raw(url: str, sql: str, *args: object) -> object:
    conn = await connect_as(url, TENANT, PROJECT)
    try:
        return await conn.fetchval(sql, *args)
    finally:
        await conn.close()


def test_graph_ids_fit_and_the_delta_cursor_moves_like_a_history_id(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            here = db.scoped(TENANT, PROJECT)
            emails = EmailMessages(here)
            common: dict[str, Any] = {"history_id": None, "code": "email.read_ok", "at": NOW, "audit": None}
            first = await emails.save_poll("outlook", [message()], cursor="skip:fake-skip.Tok~en_1", **common)
            again = await emails.save_poll("outlook", [message()], cursor=None, **common)
            assert (first, again) == (1, 0)
            box = await Mailboxes(here).get("outlook")
            assert box is not None
            assert (box.history_id, box.sync_cursor) == (None, "skip:fake-skip.Tok~en_1")  # None kept it
            await emails.save_poll("outlook", [], history_id=None, code="email.read_ok", at=NOW, audit=None,
                                   cursor="delta:fake-delta-Tok+en/=")  # fmt: skip
            box = await Mailboxes(here).get("outlook")
            assert box is not None
            assert box.sync_cursor == "delta:fake-delta-Tok+en/="
            async with here.connection() as conn:  # connecting again starts afresh: no token
                await start_in(
                    conn, here, "outlook", address="support@example.com", since=NOW, history_id=None
                )
            box = await Mailboxes(here).get("outlook")
            assert box is not None
            assert box.sync_cursor is None

    run(body())


def test_a_mailbox_that_was_stopped_and_connected_again_stands_as_its_polls_say(test_db: ScratchDb) -> None:
    """Seen live on 31 Dec 2026: the old stop reason was taken for how the newest read ended."""

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            here = db.scoped(TENANT, PROJECT)

            async def database() -> Database:
                return db

            async def link() -> Link:
                where = WorkspaceRow(workspace_id=PROJECT, slug="shop", name="Shop")
                return (await connection_links(database, TENANT)(where))["outlook"]

            assert await link() == Link("live", None, None)  # connected, and not asked for mail yet
            hour = timedelta(hours=1)
            await Connections(here).change(
                "outlook", "refused_now_writes", slots=(), by=OWNER, at=NOW + hour,
                audit=Ledger(db, TENANT).chained(draft("email.scope_refused")),
                read_code="email.scopes_widened",
            )  # fmt: skip
            assert (await link()).status == "refused_now_writes"
            await _connect(db, NOW + 2 * hour)
            stays = await Connections(here).get("outlook")
            assert stays is not None
            assert (stays.status, stays.last_read_code) == ("live", "email.scopes_widened")  # the old reason
            assert await link() == Link("live", None, None)
            polled = NOW + 3 * hour
            await Mailboxes(here).polled("outlook", "email.read_ok", at=polled)
            assert await link() == Link("live", polled, "email.read_ok")
            await Mailboxes(here).refresh_refused("outlook", "email.refresh_refused", at=polled)
            assert await link() == Link("live", polled, "email.refresh_refused")  # a real failure shows

    run(body())


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("provider_message_id", "AAMk/../me"),
        ("provider_message_id", "AAMk.x"),
        ("provider_message_id", "AA=Mk"),  # padding only at the end
        ("provider_message_id", "x" * 257),
        ("provider_thread_id", "AAQk?x"),
    ],
)
def test_the_database_refuses_an_id_that_is_not_graphs_shape(
    test_db: ScratchDb, column: str, value: str
) -> None:
    run(_connect_only(test_db))
    sql = (
        "INSERT INTO agentzaaheen.email_messages (id, tenant_id, project_id, connector, provider_message_id,"
        " provider_thread_id, received_at, fetched_at, sender, subject, body, body_cut, body_expires_at,"
        " attachments, spf, dkim, dmarc) VALUES ($1, $2, $3, 'outlook', $4, $5, $6, $6, 'a@example.com', 's',"
        " 'b', false, $7, '[]'::jsonb, 'pass', 'pass', 'pass')"
    )
    ids = {"provider_message_id": GRAPH_ID, "provider_thread_id": THREAD_ID, column: value}
    with pytest.raises(asyncpg.CheckViolationError):
        run(_raw(test_db.app_url, sql, uuid4(), TENANT, PROJECT, ids["provider_message_id"],
                 ids["provider_thread_id"], NOW, NOW + timedelta(days=30)))  # fmt: skip


@pytest.mark.parametrize(
    "cursor", ["https://evil.example.com/x", "delta:", "next:abc", "delta:a b", "delta:" + "x" * 4001]
)
def test_the_database_refuses_a_cursor_that_is_not_a_marked_token(test_db: ScratchDb, cursor: str) -> None:
    run(_connect_only(test_db))
    with pytest.raises(asyncpg.CheckViolationError):
        run(
            _raw(
                test_db.app_url,
                "UPDATE agentzaaheen.email_mailboxes SET sync_cursor = $1 RETURNING 1",
                cursor,
            )
        )


async def _connect_only(test_db: ScratchDb) -> None:
    async with open_db(test_db.app_url) as db:
        await _connect(db)


def test_a_rotated_token_replaces_the_old_one_and_restarts_the_count(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            here = db.scoped(TENANT, PROJECT)
            boxes = Mailboxes(here)
            assert await boxes.refresh_refused("outlook", "email.refresh_refused", at=NOW) == 1
            assert await boxes.rotate_token("outlook", sealed("oauth_reader", b"n" * 40))
            kept = await SealedSecrets(here).get(sealed("oauth_reader").slot)
            assert kept is not None
            assert kept.ciphertext == b"n" * 40
            box = await boxes.get("outlook")
            assert box is not None
            assert box.refresh_failures == 0
            secret = await SealedSecrets(here).get(sealed("oauth_client_secret").slot)
            assert secret is not None
            assert secret.ciphertext == b"c" * 40  # only the refresh token's slot moved

    run(body())


def test_a_rotation_never_brings_back_a_token_a_disconnect_deleted(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            here = db.scoped(TENANT, PROJECT)
            slots = (sealed("oauth_reader").slot, sealed("oauth_client_secret").slot)
            assert await Connections(here).change(
                "outlook", "disconnected", slots=slots, by=OWNER, at=NOW,
                audit=Ledger(db, TENANT).chained(draft("connections.disconnect")),
            )  # fmt: skip
            assert not await Mailboxes(here).rotate_token("outlook", sealed("oauth_reader", b"n" * 40))
            assert await SealedSecrets(here).get(sealed("oauth_reader").slot) is None

    run(body())


def test_a_rotation_on_a_failing_connection_is_not_kept(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            here = db.scoped(TENANT, PROJECT)
            assert await Connections(here).change(
                "outlook", "failing", slots=(), by=OWNER, at=NOW, read_code="email.reconnect_needed",
                audit=Ledger(db, TENANT).chained(draft("email.reconnect_needed")),
            )  # fmt: skip
            assert not await Mailboxes(here).rotate_token("outlook", sealed("oauth_reader", b"n" * 40))
            kept = await SealedSecrets(here).get(sealed("oauth_reader").slot)
            assert kept is not None
            assert kept.ciphertext == b"c" * 40

    run(body())
