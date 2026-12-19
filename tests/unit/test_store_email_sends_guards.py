"""Senders and sends in the store (migration 0048, ADR-SEC-002): their own guards, over a stand-in connection.

No database: each statement is answered by the piece of SQL it holds, so these show what is sent and in
which order (caps before the approval, the audit last), and what is refused before any call. The real
tables, their triggers and walls are in ``tests/integration/test_email_sends.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.sdk.email_send import SendAnswer
from agentzaaheen.core.store import Database, SealedRow, SlotKey, StoreError
from agentzaaheen.core.store.db import Scoped
from agentzaaheen.core.store.email_sends import (
    EmailSenders,
    EmailSends,
    NewSend,
    ReplyTarget,
    SenderRow,
    SendRow,
    stop_sender_in,
)

AT = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
HASH = "a" * 64
ACTION = UUID("11111111-2222-4333-8444-555555555555")
EMAIL = UUID("22222222-3333-4444-8555-666666666666")
USER = UUID("33333333-4444-4555-8666-777777777777")


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


@dataclass
class _Conn:
    """Answers each statement by the first piece of SQL it holds (else None)."""

    answers: dict[str, object] = field(default_factory=dict)
    calls: list[tuple[str, tuple[object, ...]]] = field(default_factory=list)

    def _answer(self, sql: str, args: tuple[object, ...]) -> object:
        self.calls.append((sql, args))
        for piece, value in self.answers.items():
            if piece in sql:
                return value
        return None

    async def fetchrow(self, sql: str, *args: object) -> object:
        return self._answer(sql, args)

    async def fetchval(self, sql: str, *args: object) -> object:
        return self._answer(sql, args)

    async def fetch(self, sql: str, *args: object) -> object:
        return self._answer(sql, args) or []

    async def execute(self, sql: str, *args: object) -> str:
        self._answer(sql, args)
        return "UPDATE 1"

    def ran(self, piece: str) -> list[tuple[object, ...]]:
        return [args for sql, args in self.calls if piece in sql]


@dataclass
class _Scope:
    conn: _Conn
    tenant_id: UUID = field(default_factory=uuid4)
    workspace: UUID = field(default_factory=uuid4)

    def require_workspace(self) -> UUID:
        return self.workspace

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        yield self.conn

    @asynccontextmanager
    async def write(self, what: str) -> AsyncIterator[_Conn]:
        yield self.conn


class _Db:
    def scoped(self, tenant_id: UUID) -> _Scope:
        return _Scope(_Conn(), tenant_id)


def audit(scope: _Scope) -> Any:  # the chain step the policy hands in
    draft = AuditDraft(
        at=AT, actor="user:x", action="email.send_approved", outcome=AuditOutcome.ALLOW,
        reason_code="email.sent", correlation_id=uuid4(), project_id=scope.workspace,
        target_ref=f"action:{ACTION}", details={},
    )  # fmt: skip
    return Ledger(cast(Database, _Db()), scope.tenant_id).chained(draft)


def new(**kw: Any) -> NewSend:  # each field named
    fields: dict[str, Any] = {
        "action_id": ACTION, "connector": "gmail", "email_id": EMAIL, "thread_ref": "thread-1",
        "recipient_hash": HASH, "content_hash": "b" * 64, "approved_by": USER, "approved_at": AT,
    }  # fmt: skip
    fields.update(kw)
    return NewSend(**fields)


SENDER_ID = "5" * 12 + "-" + "s" * 32 + ".apps.example"  # a made-up sender app (ADR-SEC-002 amendment c)


def sealed(
    scope: _Scope, *, connector: str = "gmail", workspace: UUID | None = None, name: str = "oauth_sender"
) -> SealedRow:
    slot = SlotKey(scope.tenant_id, workspace or scope.workspace, connector, name, "production")
    return SealedRow(slot, 1, "key", b"w" * 60, b"c" * 40, AT, "read_write")


SENDER = {
    "connector": "gmail", "address": "support@example.com", "status": "live", "connected_by": "user:x",
    "connected_at": AT, "changed_by": "user:x", "changed_at": AT, "last_check_at": AT,
    "last_check_code": "email.sender_ok", "refresh_failures": 0,
}  # fmt: skip
SEND = {
    "action_id": ACTION, "connector": "gmail", "email_id": EMAIL, "thread_ref": "thread-1",
    "content_hash": "b" * 64, "approved_by": USER, "approved_at": AT, "state": "maybe", "sending_at": AT,
    "finished_at": None, "reached": "maybe", "code": "email.no_answer", "provider_ref": None,
}  # fmt: skip


# ---- a new send's shape -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"recipient_hash": "customer@example.org"}, ValueError),
        ({"content_hash": "short"}, ValueError),
        ({"thread_ref": "a/b"}, ValueError),
        ({"connector": "Bad Name"}, ValueError),
        ({"approved_at": datetime(2026, 12, 7, 9, 0)}, StoreError),  # noqa: DTZ001  # naive on purpose
    ],
)
def test_a_send_keeps_only_hashes_plain_ids_and_aware_times(changes: dict[str, Any], error: type) -> None:
    with pytest.raises(error):
        new(**changes)


def test_a_reply_target_never_prints_an_address_or_a_subject() -> None:
    target = ReplyTarget(EMAIL, "gmail", "m1", "t1", None, "customer@example.org", "Private", AT, "L2")
    assert "example" not in repr(target)
    assert "Private" not in str(target)


# ---- senders -----------------------------------------------------------------------------------------


def test_a_sender_is_read_and_listed() -> None:
    conn = _Conn({"FROM agentzaaheen.email_senders": None})
    assert run(EmailSenders(cast(Scoped, _Scope(conn))).get("gmail")) is None
    conn = _Conn({"ORDER BY connector": [SENDER], "FROM agentzaaheen.email_senders": SENDER})
    senders = EmailSenders(cast(Scoped, _Scope(conn)))
    assert run(senders.get("gmail")) == SenderRow(**SENDER)  # type: ignore[arg-type]  # the row's fields
    assert run(senders.listed()) == [SenderRow(**SENDER)]  # type: ignore[arg-type]  # the row's fields


def test_a_sender_is_kept_only_beside_a_live_reader_and_audited_in_the_same_transaction() -> None:
    conn = _Conn({"FROM agentzaaheen.workspace_connectors": None})
    scope = _Scope(conn)
    senders = EmailSenders(cast(Scoped, scope))
    kept = run(senders.connect("gmail", address="support@example.com", sealed=sealed(scope), by="user:x",
                               at=AT, audit=audit(scope), client_id=SENDER_ID))  # fmt: skip
    assert kept is False
    assert conn.ran("sealed_secrets") == []
    assert conn.ran("audit_log") == []
    conn = _Conn({"FROM agentzaaheen.workspace_connectors": 1})
    scope = _Scope(conn)
    secret = sealed(scope, name="oauth_sender_secret")
    kept = run(EmailSenders(cast(Scoped, scope)).connect(
        "gmail", address="support@example.com", sealed=sealed(scope), by="user:x", at=AT, audit=audit(scope),
        client_id=SENDER_ID, tenant="organizations", more_keys=(secret,),
    ))  # fmt: skip
    assert kept is True
    order = [sql for sql, _ in conn.calls]
    assert sum("INSERT INTO agentzaaheen.sealed_secrets" in sql for sql in order) == 2  # token and secret
    upsert = conn.ran("INSERT INTO agentzaaheen.email_senders")[0]
    # then shared_send (0066), and the sender's own app: its client id and directory (0068)
    assert upsert[2:] == (
        "gmail",
        "support@example.com",
        "user:x",
        AT,
        "email.sender_ok",
        False,
        SENDER_ID,
        "organizations",
    )
    assert "audit_log" in order[-1]


def test_a_sender_slot_of_another_workspace_or_connector_is_refused() -> None:
    scope = _Scope(_Conn())
    senders = EmailSenders(cast(Scoped, scope))
    with pytest.raises(StoreError, match="another workspace"):
        run(senders.connect("gmail", address="a@example.com", sealed=sealed(scope, connector="outlook"),
                            by="user:x", at=AT, audit=audit(scope), client_id=SENDER_ID))  # fmt: skip
    with pytest.raises(StoreError, match="another workspace"):  # its app's secret too
        run(senders.connect("gmail", address="a@example.com", sealed=sealed(scope), client_id=SENDER_ID,
                            more_keys=(sealed(scope, workspace=uuid4(), name="oauth_sender_secret"),),
                            by="user:x", at=AT, audit=audit(scope)))  # fmt: skip
    with pytest.raises(StoreError, match="another workspace"):
        run(senders.rotate_token("gmail", sealed(scope, workspace=uuid4())))
    other = sealed(scope, workspace=uuid4()).slot
    with pytest.raises(StoreError, match="another workspace"):
        run(senders.stop("gmail", "disconnected", slot=other, by="user:x", at=AT, code="email.x",
                         audit=audit(scope)))  # fmt: skip
    with pytest.raises(StoreError, match="another workspace"):
        run(senders.stop("gmail", "disconnected", slot=None, more_slots=(other,), by="user:x", at=AT,
                         code="email.x", audit=audit(scope)))  # fmt: skip


def test_stopping_a_sender_deletes_its_token_and_audits_or_writes_nothing() -> None:
    conn = _Conn({"UPDATE agentzaaheen.email_senders SET status": None})
    scope = _Scope(conn)
    slot = sealed(scope).slot
    stopped = run(EmailSenders(cast(Scoped, scope)).stop(
        "gmail", "disconnected", slot=slot, by="user:x", at=AT, code="email.sender_disconnected",
        audit=audit(scope),
    ))  # fmt: skip
    assert stopped is False
    assert conn.ran("sealed_secrets") == []
    assert conn.ran("audit_log") == []
    conn = _Conn({"UPDATE agentzaaheen.email_senders SET status": "gmail"})
    scope = _Scope(conn)
    stopped = run(EmailSenders(cast(Scoped, scope)).stop(
        "gmail", "refused_now_writes", slot=sealed(scope).slot, by="system:email-sender", at=AT,
        code="email.sender_scopes_changed", audit=audit(scope),
    ))  # fmt: skip
    assert stopped is True
    assert conn.ran("DELETE FROM agentzaaheen.sealed_secrets")
    assert conn.ran("UPDATE agentzaaheen.email_senders SET status")[0][3] == "refused_now_writes"
    conn = _Conn({"UPDATE agentzaaheen.email_senders SET status": "gmail"})
    scope = _Scope(conn)
    assert run(EmailSenders(cast(Scoped, scope)).stop(
        "gmail", "failing", slot=None, by="system:email-sender", at=AT, code="email.x", audit=audit(scope)
    ))  # fmt: skip
    assert conn.ran("sealed_secrets") == []


def test_a_sender_status_must_be_known() -> None:
    with pytest.raises(ValueError, match="status"):
        run(stop_sender_in(_Conn(), cast(Scoped, _Scope(_Conn())), "gmail", "gone", by="user:x", at=AT,  # type: ignore[arg-type]  # on purpose
                           code="email.x"))  # fmt: skip


def test_the_daily_check_and_refused_refreshes_are_written_down() -> None:
    conn = _Conn({"refresh_failures = 0": "gmail", "refresh_failures + 1": 2})
    senders = EmailSenders(cast(Scoped, _Scope(conn)))
    assert run(senders.checked("gmail", "email.sender_ok", at=AT)) is True
    assert run(senders.refresh_refused("gmail", "email.sender_refresh_refused", at=AT)) == 2
    assert run(EmailSenders(cast(Scoped, _Scope(_Conn()))).refresh_refused("gmail", "email.x", at=AT)) == 0


def test_a_rotated_sender_token_is_kept_only_for_a_live_sender() -> None:
    conn = _Conn({"UPDATE agentzaaheen.sealed_secrets": None})
    scope = _Scope(conn)
    assert run(EmailSenders(cast(Scoped, scope)).rotate_token("gmail", sealed(scope))) is False
    conn = _Conn({"UPDATE agentzaaheen.sealed_secrets": "oauth_sender"})
    scope = _Scope(conn)
    assert run(EmailSenders(cast(Scoped, scope)).rotate_token("gmail", sealed(scope))) is True
    assert conn.ran("refresh_failures = 0")


# ---- sends ---------------------------------------------------------------------------------------------


def test_a_reply_target_and_counts_are_read_from_the_store() -> None:
    target = {"id": EMAIL, "connector": "gmail", "message_ref": "m1", "thread_ref": "t1",
              "internet_message_id": "<a@x.example>", "sender": "customer@example.org", "subject": "Hi",
              "received_at": AT, "mail_class": "L2"}  # fmt: skip
    conn = _Conn({"FROM agentzaaheen.email_messages AS m": target, "count(*) FILTER": (4, 1, 0)})
    sends = EmailSends(cast(Scoped, _Scope(conn)))
    assert run(sends.target(EMAIL)) == ReplyTarget(**target)  # type: ignore[arg-type]  # the row's fields
    assert run(sends.counts("gmail", "t1", HASH, AT)) == (4, 1, 0)
    assert conn.ran("count(*) FILTER")[0][2] == AT - timedelta(days=1)
    empty = EmailSends(cast(Scoped, _Scope(_Conn())))
    assert run(empty.target(EMAIL)) is None
    assert run(empty.counts("gmail", "t1", HASH, AT)) == (0, 0, 0)


@pytest.mark.parametrize(
    ("counts", "verdict"),
    [((0, 0, 1), "thread_busy"), ((50, 0, 0), "workspace_cap"), ((10, 3, 0), "recipient_cap")],
)
def test_a_send_over_a_cap_writes_nothing(counts: tuple[int, int, int], verdict: str) -> None:
    conn = _Conn({"count(*) FILTER": counts})
    scope = _Scope(conn)
    assert run(EmailSends(cast(Scoped, scope)).begin(new(), audit=audit(scope))) == verdict
    assert conn.ran("pg_advisory_xact_lock")  # counted under the workspace's lock
    assert conn.ran("UPDATE agentzaaheen.actions") == []
    assert conn.ran("audit_log") == []


def test_a_send_already_decided_writes_nothing() -> None:
    conn = _Conn({"count(*) FILTER": (0, 0, 0), "UPDATE agentzaaheen.actions SET status = 'approved'": None})
    scope = _Scope(conn)
    assert run(EmailSends(cast(Scoped, scope)).begin(new(), audit=audit(scope))) == "already_decided"
    assert conn.ran("INSERT INTO agentzaaheen.email_sends") == []


def test_a_send_begins_approved_then_sending_and_is_audited_last() -> None:
    conn = _Conn({
        "count(*) FILTER": None, "UPDATE agentzaaheen.actions SET status = 'approved'": ACTION,
        "SET state = 'sending'": ACTION,
    })  # fmt: skip
    scope = _Scope(conn)
    assert run(EmailSends(cast(Scoped, scope)).begin(new(), audit=audit(scope))) == "begun"
    order = [sql for sql, _ in conn.calls]
    approve = next(i for i, sql in enumerate(order) if "SET status = 'approved'" in sql)
    insert = next(i for i, sql in enumerate(order) if "INSERT INTO agentzaaheen.email_sends" in sql)
    sending = next(i for i, sql in enumerate(order) if "SET state = 'sending'" in sql)
    assert approve < insert < sending
    assert "audit_log" in order[-1]
    assert conn.ran("INSERT INTO agentzaaheen.email_sends")[0][2:] == (
        ACTION, "gmail", EMAIL, "thread-1", HASH, "b" * 64, USER, AT,
    )  # fmt: skip


def test_a_finished_send_ends_its_proposal_too_but_a_maybe_does_not() -> None:
    conn = _Conn({"UPDATE agentzaaheen.email_sends SET state = $4": ACTION})
    scope = _Scope(conn)
    sends = EmailSends(cast(Scoped, scope))
    assert run(
        sends.finish(ACTION, SendAnswer("sent", "yes", "email.sent", "ref-1"), at=AT, audit=audit(scope))
    )
    finished = conn.ran("UPDATE agentzaaheen.actions SET status = $4")
    assert finished[0][3:] == ("sent", AT, "email.sent")
    conn = _Conn({"UPDATE agentzaaheen.email_sends SET state = $4": ACTION})
    scope = _Scope(conn)
    maybe = SendAnswer("maybe", "maybe", "email.no_answer")
    assert run(EmailSends(cast(Scoped, scope)).finish(ACTION, maybe, at=AT, audit=audit(scope)))
    assert conn.ran("UPDATE agentzaaheen.actions") == []
    assert conn.ran("UPDATE agentzaaheen.email_sends")[0][-1] == ["sending"]


def test_a_send_that_was_not_open_moves_nothing() -> None:
    conn = _Conn()
    scope = _Scope(conn)
    failed = SendAnswer("failed", "no", "email.not_sent")
    assert not run(EmailSends(cast(Scoped, scope)).finish(ACTION, failed, at=AT, audit=audit(scope)))
    assert conn.ran("audit_log") == []


def test_a_send_keeps_only_a_short_code_and_a_plain_ref() -> None:
    scope = _Scope(_Conn())
    with pytest.raises(ValueError, match="short code"):
        run(EmailSends(cast(Scoped, scope)).finish(ACTION, SendAnswer("sent", "yes", "Sent!"), at=AT,
                                                   audit=audit(scope)))  # fmt: skip
    with pytest.raises(ValueError, match="short code"):
        run(EmailSends(cast(Scoped, scope)).finish(ACTION, SendAnswer("sent", "yes", "email.sent", "a b"),
                                                   at=AT, audit=audit(scope)))  # fmt: skip


def test_the_reader_settles_a_maybe_as_sent_or_failed() -> None:
    conn = _Conn({"UPDATE agentzaaheen.email_sends SET state = $4": ACTION})
    scope = _Scope(conn)
    sends = EmailSends(cast(Scoped, scope))
    assert run(sends.settle(ACTION, sent=True, reached="maybe", code="email.found_in_thread", at=AT,
                            audit=audit(scope)))  # fmt: skip
    moved = conn.ran("UPDATE agentzaaheen.email_sends")[0]
    assert moved[3:5] == ("sent", "yes")
    assert moved[-1] == ["maybe", "sending"]
    assert run(sends.settle(ACTION, sent=False, reached="maybe", code="email.not_in_thread", at=AT,
                            audit=audit(scope)))  # fmt: skip
    assert conn.ran("UPDATE agentzaaheen.email_sends")[1][3:5] == ("failed", "maybe")


def test_sends_are_listed_one_recent_and_unsettled() -> None:
    conn = _Conn({"ORDER BY approved_at DESC": [SEND], "LIMIT 20": [SEND], "AND action_id = $3": SEND})
    sends = EmailSends(cast(Scoped, _Scope(conn)))
    row = SendRow(**SEND)  # type: ignore[arg-type]  # the row's fields
    assert run(sends.one(ACTION)) == row
    assert run(sends.recent()) == [row]
    assert run(sends.unsettled("gmail", started_before=AT)) == [row]
    assert run(EmailSends(cast(Scoped, _Scope(_Conn()))).one(ACTION)) is None
    with pytest.raises(ValueError, match="1 to 50"):
        run(sends.recent(0))
