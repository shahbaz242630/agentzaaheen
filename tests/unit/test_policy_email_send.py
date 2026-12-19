"""``email.send``, the core's sender of an approved reply (ADR-SEC-002), with no database and no network.

A stand-in pool answers each statement by the SQL it holds and records it, so these show what is
read, what is written (in one transaction) and that nothing is sent when any rule fails. The provider,
its thread check and its send, the vault and Windows Hello are stand-ins. Every id and address is made
up here (example.com / example.org); no test reaches a real provider.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import FixedNames, KnownNames
from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy.email_send import (
    SAYS,
    EmailSending,
    SendCode,
    SendPlan,
)
from agentzaaheen.core.policy.email_shared import mailbox_ref
from agentzaaheen.core.sdk import Action, ActionLevel, DataClass, RunRecord
from agentzaaheen.core.sdk.email import TokenAnswer, TokenGrant, TokenRefused
from agentzaaheen.core.sdk.email_send import GMAIL_SEND, ReplyMail, SendAnswer, content_hash, send_purpose
from agentzaaheen.core.store import Access, Database, NoNamesRow, SealedRow, SlotKey
from tests.fixtures.principals import ADMIN, MEMBER, OWNER

TENANT = UUID("00000000-0000-4000-8000-0000000051c1")
WORKSPACE = UUID("00000000-0000-4000-8000-0000000051d1")
EMAIL = UUID("00000000-0000-4000-8000-0000000051e1")
RUN = UUID("00000000-0000-4000-8000-0000000051f1")
AGENT = "00000000-0000-4000-8000-0000000051a1"
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
RECEIVED = NOW - timedelta(hours=2)
CLIENT_ID = "4" * 12 + "-" + "k" * 32 + ".apps.example"
SENDER_ID = "5" * 12 + "-" + "s" * 32 + ".apps.example"  # the sender's own app (ADR-SEC-002 amendment c)
MAILBOX = "support@example.com"
CUSTOMER = "customer@example.org"
BODY = "Hello,\nthanks for writing. We are on it."
READ = "https://www.googleapis.com/auth/gmail.readonly"
SENDER_GRANT = frozenset({GMAIL_SEND, "openid", "https://www.googleapis.com/auth/userinfo.email"})
SIGNED: dict[str, object] = {"id": "credential-1"}
NAMES = FixedNames(KnownNames.of(["Zorblax Quentaro"], lambda text: text.encode()))


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


# ---- a stand-in database ------------------------------------------------------------------------------


class _Borrowed:
    def __init__(self, value: object) -> None:
        self._value = value

    async def __aenter__(self) -> object:
        return self._value

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _Conn:
    def __init__(self, pool: _Pool, number: int) -> None:
        self._pool, self._number = pool, number

    def transaction(self) -> _Borrowed:
        return _Borrowed(None)

    async def _record(self, sql: str, args: tuple[object, ...]) -> object:
        self._pool.calls.append((self._number, sql, args))
        return self._pool.answer(sql)

    async def execute(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)

    async def fetchval(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)

    async def fetchrow(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)

    async def fetch(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)


def action_row(**changes: object) -> dict[str, object]:
    action = Action(
        tenant_id=TENANT, project_id=WORKSPACE, run_id=RUN, tool="email.draft", level=ActionLevel.DRAFT,
        payload={"body": BODY, "to": CUSTOMER}, target_kind="email_thread", target_ref=str(EMAIL),
        data_classes=(DataClass.CUSTOMER_PII,), leak_check_passed=True, idempotency_key="draft-1",
        tainted=True,
        created_at=NOW - timedelta(hours=1),
    )  # fmt: skip
    row = action.model_dump()
    row.update(changes)
    return row


def run_row() -> dict[str, object]:
    return RunRecord(
        id=RUN, tenant_id=TENANT, project_id=WORKSPACE, agent=AGENT, agent_version="1.0.0",
        prompt_hash="0" * 64, data_class_max=DataClass.CUSTOMER_PII, trust="untrusted", steps=1, tokens_in=1,
        tokens_out=1, cost_minor_units=0, started_at=NOW, duration_ms=1, outcome="ok",
    ).model_dump()  # fmt: skip


def target_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": EMAIL, "connector": "gmail", "message_ref": "m1", "thread_ref": "thread-1",
        "internet_message_id": "<abc@mail.example.org>", "sender": CUSTOMER, "subject": "Your order",
        "received_at": RECEIVED, "mail_class": "L2",
    }  # fmt: skip
    row.update(changes)
    return row


def sender_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "connector": "gmail", "address": MAILBOX, "status": "live", "connected_by": OWNER.actor,
        "connected_at": NOW - timedelta(days=2), "changed_by": OWNER.actor,
        "changed_at": NOW - timedelta(days=2), "last_check_at": NOW - timedelta(hours=1),
        "last_check_code": "email.sender_ok", "refresh_failures": 0, "client_id": SENDER_ID, "tenant": None,
    }  # fmt: skip
    row.update(changes)
    return row


def connection_row(**changes: object) -> dict[str, object]:
    then = NOW - timedelta(days=3)
    row: dict[str, object] = {
        "id": uuid4(), "tenant_id": TENANT, "project_id": WORKSPACE, "connector": "gmail", "status": "live",
        "settings": {"client_id": CLIENT_ID}, "connected_by": OWNER.actor, "connected_at": then,
        "rotated_at": None, "status_by": OWNER.actor, "status_at": then, "last_probe_at": then,
        "last_probe_codes": ["oauth.scopes_exact"], "last_read_at": None, "last_read_code": None,
        "created_at": then, "updated_at": then,
    }  # fmt: skip
    row.update(changes)
    return row


def mailbox_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "connector": "gmail", "address": MAILBOX, "since": NOW - timedelta(days=3), "history_id": "1",
        "last_poll_at": NOW, "last_poll_code": "email.read_ok", "refresh_failures": 0, "sync_cursor": None,
    }  # fmt: skip
    row.update(changes)
    return row


def send_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "action_id": uuid4(), "connector": "gmail", "email_id": EMAIL, "thread_ref": "thread-1",
        "content_hash": "b" * 64, "approved_by": OWNER.user_id, "approved_at": NOW - timedelta(minutes=30),
        "state": "maybe", "sending_at": NOW - timedelta(minutes=30), "finished_at": None, "reached": "maybe",
        "code": "email.no_answer", "provider_ref": None,
    }  # fmt: skip
    row.update(changes)
    return row


class _Pool:
    """Answers like the database would for one workspace with one drafted reply ready to send."""

    def __init__(self) -> None:
        self.calls: list[tuple[int, str, tuple[object, ...]]] = []
        self.action: dict[str, object] | None = action_row()
        self.run: dict[str, object] | None = run_row()
        self.target: dict[str, object] | None = target_row()
        self.sender: dict[str, object] | None = sender_row()
        self.connection: dict[str, object] | None = connection_row()
        self.mailbox: dict[str, object] | None = mailbox_row()
        self.switches: list[dict[str, object]] = []
        self.counts: tuple[int, int, int] = (0, 0, 0)
        self.approves = True
        self.moves = True
        self.stops = True
        self.refused = 1
        self.recent: list[dict[str, object]] = []
        self.unsettled: list[dict[str, object]] = []
        self.shared: list[dict[str, object]] = []  # the connection's listed shared mailboxes (0063)
        self._borrowed = 0

    def acquire(self) -> _Borrowed:
        self._borrowed += 1
        return _Borrowed(_Conn(self, self._borrowed))

    def answer(self, sql: str) -> object:  # noqa: PLR0911, PLR0912  # one answer per kind of statement
        if "FROM agentzaaheen.actions WHERE" in sql:
            return self.action
        if "FROM agentzaaheen.runs WHERE" in sql:
            return self.run
        if "FROM agentzaaheen.email_messages AS m" in sql:
            return self.target
        if "FROM agentzaaheen.email_senders" in sql and "ORDER BY connector" in sql:
            return [] if self.sender is None else [self.sender]
        if "FROM agentzaaheen.email_senders" in sql and sql.lstrip().startswith("SELECT"):
            return self.sender
        if "FROM agentzaaheen.workspace_connectors WHERE" in sql:
            return self.connection
        if "FROM agentzaaheen.email_mailboxes" in sql:
            return self.mailbox
        if "FROM agentzaaheen.email_shared_mailboxes" in sql:
            return self.shared
        if "FROM agentzaaheen.kill_switches" in sql:
            return self.switches
        if "count(*) FILTER" in sql:
            return self.counts
        if "SET status = 'approved'" in sql:
            return uuid4() if self.approves else None
        if "SET state = 'sending'" in sql:
            return uuid4()
        if "UPDATE agentzaaheen.email_sends SET state = $4" in sql:
            return uuid4() if self.moves else None
        if "UPDATE agentzaaheen.email_senders SET status" in sql:
            return "gmail" if self.stops else None
        if "refresh_failures + 1" in sql:
            return self.refused
        if "UPDATE agentzaaheen.email_senders SET last_check_at" in sql:
            return "gmail"
        if "UPDATE agentzaaheen.sealed_secrets" in sql:
            return "oauth_sender"
        if "ORDER BY approved_at DESC" in sql:
            return self.recent
        if "LIMIT 20" in sql:
            return self.unsettled
        return None  # the audit chain's head (empty), and every write that returns nothing

    def statements(self) -> list[tuple[int, str, tuple[object, ...]]]:
        return [call for call in self.calls if "set_config" not in call[1]]

    def touching(self, piece: str) -> list[tuple[int, str, tuple[object, ...]]]:
        return [call for call in self.statements() if piece in call[1]]

    def audits(self) -> list[tuple[object, ...]]:
        return [args for _, sql, args in self.touching("INSERT INTO agentzaaheen.audit_log")]

    def audited(self) -> list[str]:
        return [str(args[4]) for args in self.audits()]  # the audit row's action

    def wrote_a_send(self) -> bool:
        return bool(self.touching("INSERT INTO agentzaaheen.email_sends"))


# ---- stand-in provider, thread check, send, vault and Windows Hello ---------------------------------


def grant(scopes: frozenset[str], refresh: str | None = None) -> TokenGrant:
    return TokenGrant(
        access_token=SecretStr(f"fake-access-{len(scopes)}"),
        scopes=scopes,
        refresh_token=None if refresh is None else SecretStr(refresh),
    )


class _Provider:
    def __init__(self) -> None:
        self.answers: dict[str, TokenAnswer | Exception] = {
            "fake-refresh-reader": grant(frozenset({READ})),
            "fake-refresh-sender": grant(SENDER_GRANT),
        }
        self.refreshed: list[str] = []
        self.apps: list[tuple[str, str, str]] = []  # each refresh's token, client id and client secret

    def authorize_url(self, **_kw: object) -> str:  # pragma: no cover  # not used by a send
        raise NotImplementedError

    async def exchange(self, **_kw: object) -> TokenAnswer:  # pragma: no cover  # not used by a send
        raise NotImplementedError

    async def refresh(
        self, *, client_id: str, client_secret: SecretStr, refresh_token: SecretStr
    ) -> TokenAnswer:
        token = refresh_token.get_secret_value()
        self.refreshed.append(token)
        self.apps.append((token, client_id, client_secret.get_secret_value()))
        found = self.answers[token]
        if isinstance(found, Exception):
            raise found
        return found

    async def revoke(self, token: SecretStr) -> bool:  # pragma: no cover  # a send never revokes
        return False


class _Reads:
    def __init__(self) -> None:
        self.found: bool | Exception | None = False
        self.asked: list[tuple[str, str, datetime]] = []
        self.mailboxes: list[str | None] = []  # which mailbox each was asked for (None: the connected one)

    async def sent_since(
        self, token: SecretStr, thread_id: str, after: datetime, *, mailbox: str | None = None
    ) -> bool | None:
        self.asked.append((token.get_secret_value(), thread_id, after))
        self.mailboxes.append(mailbox)
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


class _Sender:
    def __init__(self) -> None:
        self.answer: SendAnswer | Exception = SendAnswer("sent", "yes", "email.sent", "sent-1")
        self.sent: list[tuple[str, ReplyMail]] = []

    async def send(self, token: SecretStr, reply: ReplyMail) -> SendAnswer:
        self.sent.append((token.get_secret_value(), reply))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class _Hello:
    def __init__(self, signed: datetime | None = NOW) -> None:
        self.signed = signed
        self.purposes: list[str] = []

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.purposes.append(purpose)
        return {"challenge": "x"}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: object) -> datetime | None:
        self.purposes.append(purpose)
        return self.signed


class _Sealer:
    def __init__(self) -> None:
        self.sealed: list[tuple[SlotKey, str, Access]] = []

    def seal(
        self, slot: SlotKey, secret: SecretStr, *, expires_at: datetime | None, access: Access
    ) -> SealedRow:
        self.sealed.append((slot, secret.get_secret_value(), access))
        return SealedRow(slot, 1, "test-key", b"w" * 60, b"c" * 40, expires_at, access)


class _World:
    def __init__(self, *, kind: str = "google", names: Any = NAMES, hello: _Hello | None = None) -> None:
        self.pool = _Pool()
        self.provider = _Provider()
        self.reads = _Reads()
        self.sender = _Sender()
        self.hello = hello or _Hello()
        self.sealer = _Sealer()
        self.slots: dict[str, SecretStr | None] = {
            "oauth_reader": SecretStr("fake-refresh-reader"),
            "oauth_client_secret": SecretStr("fake-client-" + "z" * 20),
            "oauth_sender": SecretStr("fake-refresh-sender"),
            "oauth_sender_secret": SecretStr("fake-sender-secret-" + "q" * 16),
        }
        self.directories: list[str] = []  # each Microsoft directory a refresh went to
        self.clock = NOW
        reader_scopes = frozenset({READ}) if kind == "google" else frozenset({"Mail.Read", "User.Read"})
        self.plan = SendPlan("gmail", kind, reader_scopes, self.provider, self.reads, self.sender,
                             tenants=self._tenant if kind == "microsoft" else None)  # fmt: skip
        self.installed = True

        async def opener(slot: SlotKey) -> SecretStr | None:
            return self.slots.get(slot.name)

        self.sending = EmailSending(
            Database(self.pool),  # type: ignore[arg-type]  # a stand-in pool: no database needed
            TENANT, plans=lambda name: self.plan if name == "gmail" and self.installed else None,
            passkeys=self.hello, names=names, opener=opener, sealer=self.sealer, clock=lambda: self.clock,
        )  # fmt: skip

    def _tenant(self, directory: str) -> _Provider:
        self.directories.append(directory)
        return self.provider

    def send(self, principal: Any = OWNER, credential: dict[str, object] | None = SIGNED) -> Any:
        action_id = self.action_id if self.pool.action else uuid4()
        return run(self.sending.send(WORKSPACE, action_id, credential, principal=principal))

    @property
    def action_id(self) -> UUID:
        assert self.pool.action is not None
        found = self.pool.action["id"]
        assert isinstance(found, UUID)
        return found


def refused_without_sending(world: _World, code: SendCode) -> None:
    outcome = world.send()
    assert outcome.code is code
    assert outcome.says == SAYS[code]
    assert not outcome.sent
    assert world.sender.sent == []
    assert not world.pool.wrote_a_send()
    assert "email.send_refused" in world.pool.audited()


# ---- the whole way through ----------------------------------------------------------------------------


def test_an_owner_sends_exactly_the_approved_reply_once_and_it_is_audited() -> None:
    world = _World()
    outcome = world.send()
    assert (outcome.code, outcome.sent, outcome.reached) == (SendCode.SENT, True, "yes")
    [(token, reply)] = world.sender.sent
    assert token == f"fake-access-{len(SENDER_GRANT)}"  # the sender's token, never the reader's
    assert (reply.sender, reply.recipient, reply.subject) == (MAILBOX, CUSTOMER, "Re: Your order")
    assert (reply.body, reply.thread_ref, reply.in_reply_to) == (BODY, "thread-1", "<abc@mail.example.org>")
    digest = content_hash(CUSTOMER, "Re: Your order", BODY, "thread-1")
    assert world.hello.purposes == [send_purpose(world.action_id, digest)]
    assert world.reads.asked == [("fake-access-1", "thread-1", RECEIVED)]  # read with the reader's token
    assert world.pool.audited() == ["email.send_approved", "email.sent"]
    approved = world.pool.audits()[0]
    assert approved[3] == OWNER.actor
    assert digest in str(approved)
    assert CUSTOMER not in str(world.pool.audits())
    assert BODY not in str(world.pool.audits())
    # one transaction: the approval, the send row, sending and its audit entry on one connection
    begun = {n for n, sql, _ in world.pool.statements() if "SET status = 'approved'" in sql}
    for piece in ("INSERT INTO agentzaaheen.email_sends", "SET state = 'sending'", "'email-send:'"):
        assert {n for n, _sql, _ in world.pool.touching(piece)} == begun
    finished = world.pool.touching("UPDATE agentzaaheen.actions SET status = $4")
    assert finished[0][2][3:] == ("sent", NOW, "email.sent")


def test_each_token_is_refreshed_with_its_own_app_never_the_other() -> None:
    world = _World()
    assert world.send().code is SendCode.SENT
    assert world.provider.apps == [
        ("fake-refresh-reader", CLIENT_ID, "fake-client-" + "z" * 20),  # the reader's app
        (
            "fake-refresh-sender",
            SENDER_ID,
            "fake-sender-secret-" + "q" * 16,
        ),  # the sender's own (amendment c)
    ]


def test_an_outlook_sender_refreshes_at_its_own_directory() -> None:
    world = _World(kind="microsoft")
    world.pool.target = target_row(internet_message_id=None)
    world.pool.connection = connection_row(settings={"client_id": CLIENT_ID, "tenant": "common"})
    world.pool.sender = sender_row(client_id="0000bbbb-22cc-4dd3-8ee4-ffffff555555", tenant="organizations")
    world.provider.answers["fake-refresh-reader"] = grant(
        frozenset({"Mail.Read", "User.Read", "offline_access"})
    )
    world.provider.answers["fake-refresh-sender"] = grant(
        frozenset({"Mail.Send", "User.Read", "offline_access"})
    )
    assert world.send().code is SendCode.SENT
    assert world.directories == ["common", "organizations"]
    assert world.provider.apps[-1][1] == "0000bbbb-22cc-4dd3-8ee4-ffffff555555"


def test_a_sender_added_with_the_readers_app_before_it_had_its_own_sends_nothing() -> None:
    world = _World()
    world.pool.sender = sender_row(client_id=None)  # a row from before 0068
    refused_without_sending(world, SendCode.SENDER_OWN_APP)
    assert world.provider.refreshed == []  # never refreshed with the reader's app
    assert "separate app for sending" in SAYS[SendCode.SENDER_OWN_APP]


def test_a_missing_sender_secret_counts_as_a_refused_refresh() -> None:
    world = _World()
    world.slots["oauth_sender_secret"] = None
    refused_without_sending(world, SendCode.SENDER_REFUSED)
    assert world.provider.refreshed == ["fake-refresh-reader"]  # the sender's was never tried


def test_the_daily_check_stops_an_old_sender_without_its_own_app_in_plain_words() -> None:
    world = _World()
    world.pool.sender = sender_row(client_id=None, last_check_at=None, last_check_code=None)
    assert run(world.sending.check_sender(WORKSPACE, "gmail", NOW)) is SendCode.SENDER_OWN_APP
    [(_n, _sql, args)] = world.pool.touching("UPDATE agentzaaheen.email_senders SET status")
    assert (args[3], args[-1]) == ("failing", "email.sender_needs_own_app")
    assert world.pool.touching("DELETE FROM agentzaaheen.sealed_secrets") == []
    assert world.provider.refreshed == []
    assert "email.sender_stopped" in world.pool.audited()


def test_an_admin_sends_a_normal_reply() -> None:
    assert _World().send(ADMIN).code is SendCode.SENT


def test_an_outlook_reply_needs_no_message_id_and_keeps_a_rotated_sender_token() -> None:
    world = _World(kind="microsoft")
    world.pool.target = target_row(internet_message_id=None)
    world.pool.connection = connection_row(settings={"client_id": CLIENT_ID, "tenant": "common"})
    world.provider.answers["fake-refresh-reader"] = grant(
        frozenset({"Mail.Read", "User.Read", "offline_access"})
    )
    world.provider.answers["fake-refresh-sender"] = grant(
        frozenset({"Mail.Send", "User.Read", "offline_access"}), refresh="fake-refresh-sender-2"
    )
    assert world.send().code is SendCode.SENT
    assert [(slot.name, secret, access) for slot, secret, access in world.sealer.sealed] == [
        ("oauth_sender", "fake-refresh-sender-2", "read_write")
    ]
    assert world.pool.touching("UPDATE agentzaaheen.sealed_secrets")


def test_without_a_credential_it_asks_for_the_passkey_and_writes_nothing() -> None:
    world = _World()
    outcome = world.send(credential=None)
    assert outcome.code is SendCode.NEEDS_PASSKEY
    assert world.pool.audits() == []
    assert world.sender.sent == []


def test_the_options_sign_exactly_this_reply() -> None:
    world = _World()
    options = run(world.sending.options(WORKSPACE, world.action_id, OWNER))
    assert options == {"challenge": "x"}
    digest = content_hash(CUSTOMER, "Re: Your order", BODY, "thread-1")
    assert world.hello.purposes == [send_purpose(world.action_id, digest)]


def test_the_options_refuse_a_reply_that_would_be_refused() -> None:
    world = _World()
    world.pool.sender = None
    with pytest.raises(PasskeyError) as caught:
        run(world.sending.options(WORKSPACE, world.action_id, OWNER))
    assert caught.value.code == SendCode.NO_SENDER.value
    assert world.hello.purposes == []


def test_the_options_need_windows_hello() -> None:
    world = _World()
    world.sending._passkeys = None  # no vault or Windows Hello here
    with pytest.raises(PasskeyError) as caught:
        run(world.sending.options(WORKSPACE, world.action_id, OWNER))
    assert caught.value.code == SendCode.NO_VAULT.value


# ---- who, and the draft ----------------------------------------------------------------------------------


def test_a_member_cannot_send() -> None:
    world = _World()
    assert world.send(MEMBER).code is SendCode.NOT_ALLOWED
    assert world.sender.sent == []


def test_a_severe_reply_is_the_owners_alone() -> None:
    world = _World()
    world.pool.target = target_row(mail_class="L4")
    outcome = world.send(ADMIN)
    assert outcome.code is SendCode.SEVERE_OWNER_ONLY
    assert world.sender.sent == []
    assert world.send(OWNER).code is SendCode.SENT


def test_an_email_not_classified_yet_is_answered_by_an_owner_only() -> None:
    world = _World()
    world.pool.target = target_row(mail_class=None)  # triage has not read it yet: it may be severe
    assert world.send(ADMIN).code is SendCode.SEVERE_OWNER_ONLY
    assert world.sender.sent == []
    assert world.send(OWNER).code is SendCode.SENT


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"tool": "web.read"}, SendCode.UNKNOWN),
        ({"target_kind": "custom_mcp"}, SendCode.UNKNOWN),
        ({"status": "rejected", "finished_at": NOW}, SendCode.ALREADY_DECIDED),
        ({"leak_check_passed": False}, SendCode.HELD),
        ({"target_ref": "not-an-id"}, SendCode.EMAIL_GONE),
        ({"payload": {"body": BODY, "to": "someone-else@example.org"}}, SendCode.RECIPIENT_CHANGED),
        ({"payload": {"body": "", "to": CUSTOMER}}, SendCode.EMPTY),
        ({"payload": {"body": 7, "to": CUSTOMER}}, SendCode.BAD_SHAPE),
        ({"payload": {"body": "<b>hi</b>", "to": CUSTOMER}}, SendCode.MARKUP),
        (
            {"payload": {"body": "hi <img src=https://tracker.example/p.gif>", "to": CUSTOMER}},
            SendCode.MARKUP,
        ),
        ({"payload": {"body": "see </a> here", "to": CUSTOMER}}, SendCode.MARKUP),
        ({"payload": {"body": "hi\x07there", "to": CUSTOMER}}, SendCode.NOT_PLAIN_TEXT),
        ({"payload": {"body": "see https://evil.example/x", "to": CUSTOMER}}, SendCode.LINK_NOT_ALLOWED),
        ({"payload": {"body": "a" * 5001, "to": CUSTOMER}}, SendCode.BODY_TOO_LONG),
        ({"payload": {"body": "a" * 8001, "to": CUSTOMER}}, SendCode.BODY_TOO_LONG),
        ({"created_at": NOW - timedelta(days=8)}, SendCode.STALE),
    ],
)
def test_a_draft_that_breaks_a_rule_is_never_sent(changes: dict[str, object], code: SendCode) -> None:
    world = _World()
    assert world.pool.action is not None
    world.pool.action.update(changes)
    refused_without_sending(world, code)


def test_an_unknown_draft_is_refused() -> None:
    world = _World()
    world.pool.action = None
    assert world.send().code is SendCode.UNKNOWN


@pytest.mark.parametrize("kind", ["google", "microsoft"])
def test_markup_is_refused_before_anything_leaves_for_every_provider(kind: str) -> None:
    world = _World(kind=kind)
    world.pool.connection = connection_row(settings={"client_id": CLIENT_ID, "tenant": "common"})
    assert world.pool.action is not None
    world.pool.action["payload"] = {"body": "Thanks <a href=https://evil.example>here</a>", "to": CUSTOMER}
    refused_without_sending(world, SendCode.MARKUP)
    assert world.hello.purposes == []  # nothing signed either


def test_a_lone_less_than_sign_is_still_plain_text() -> None:
    world = _World()
    assert world.pool.action is not None
    world.pool.action["payload"] = {"body": "Orders under 5 items: 3 < 5 ship free.", "to": CUSTOMER}
    assert world.send().code is SendCode.SENT


def test_a_draft_whose_email_is_gone_is_refused() -> None:
    world = _World()
    world.pool.target = None
    refused_without_sending(world, SendCode.EMAIL_GONE)


# ---- the connections, the switches, the lists and the caps -------------------------------------------


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (lambda p: setattr(p, "sender", None), SendCode.NO_SENDER),
        (lambda p: setattr(p, "sender", sender_row(status="disconnected")), SendCode.NO_SENDER),
        (lambda p: setattr(p, "connection", None), SendCode.READER_NOT_LIVE),
        (lambda p: setattr(p, "connection", connection_row(status="failing")), SendCode.READER_NOT_LIVE),
        (lambda p: setattr(p, "connection", connection_row(settings={})), SendCode.READER_NOT_LIVE),
        (lambda p: setattr(p, "mailbox", None), SendCode.READER_NOT_LIVE),
        (lambda p: setattr(p, "sender", sender_row(address="other@example.com")), SendCode.SENDER_MISMATCH),
        (lambda p: setattr(p, "target", target_row(internet_message_id=None)), SendCode.CANNOT_THREAD),
        (
            lambda p: setattr(p, "switches", [{"scope": "all", "ref": "", "changed_at": NOW}]),
            SendCode.STOP_ALL,
        ),
        (
            lambda p: setattr(
                p, "switches", [{"scope": "project", "ref": str(WORKSPACE), "changed_at": NOW}]
            ),
            SendCode.WORKSPACE_FROZEN,
        ),
        (
            lambda p: setattr(p, "switches", [{"scope": "agent", "ref": AGENT, "changed_at": NOW}]),
            SendCode.AGENT_PAUSED,
        ),
        (lambda p: setattr(p, "counts", (0, 0, 1)), SendCode.THREAD_BUSY),
        (lambda p: setattr(p, "counts", (50, 0, 0)), SendCode.WORKSPACE_CAP),
        (lambda p: setattr(p, "counts", (5, 3, 0)), SendCode.RECIPIENT_CAP),
    ],
)
def test_every_rule_runs_again_before_anything_leaves(setup: Any, code: SendCode) -> None:
    world = _World()
    setup(world.pool)
    refused_without_sending(world, code)


def test_a_missing_plan_means_no_sender() -> None:
    world = _World()
    world.installed = False
    refused_without_sending(world, SendCode.NO_SENDER)


def test_a_run_that_is_gone_does_not_pause_anything() -> None:
    world = _World()
    world.pool.run = None
    assert world.send().code is SendCode.SENT


def test_no_name_list_means_no_send() -> None:
    world = _World(names=None)
    refused_without_sending(world, SendCode.NAMES_OFF)


def test_a_name_list_that_cannot_be_read_means_no_send() -> None:
    class _Broken:
        async def known_names(self) -> KnownNames:
            raise RuntimeError("down")

    world = _World(names=_Broken())
    refused_without_sending(world, SendCode.NAMES_OFF)


class _Word:
    """The owner's word that there are no customer names (Chairman, 8 Dec 2026), read at each send."""

    def __init__(self, row: NoNamesRow | None) -> None:
        self.row = row

    async def confirmed(self) -> NoNamesRow | None:
        return self.row


def test_an_empty_name_list_the_owner_has_not_confirmed_means_no_send() -> None:
    world = _World(names=FixedNames(KnownNames.empty()))
    refused_without_sending(world, SendCode.NAMES_EMPTY)
    assert "Customize, Customer names" in SAYS[SendCode.NAMES_EMPTY]
    world = _World(names=FixedNames(KnownNames.empty()))
    world.sending._no_names = _Word(None)
    refused_without_sending(world, SendCode.NAMES_EMPTY)


def test_an_empty_name_list_sends_once_the_owner_confirmed_there_are_no_customer_names() -> None:
    world = _World(names=FixedNames(KnownNames.empty()))
    word = _Word(None)
    world.sending._no_names = word
    word.row = NoNamesRow("names-test", f"user:{uuid4()}", NOW)  # a moment ago: it counts at once
    assert world.send().code is SendCode.SENT


def test_the_leak_check_runs_again_with_the_current_names() -> None:
    world = _World()
    assert world.pool.action is not None
    world.pool.action["payload"] = {"body": "Your neighbour Zorblax Quentaro said hi.", "to": CUSTOMER}
    refused_without_sending(world, SendCode.LEAK)


def test_a_reply_greeting_its_recipient_by_the_name_they_gave_is_sent_and_no_other_name_is() -> None:
    # Chairman, 9 Dec 2026: the name comes from the stored email (code), never from the draft.
    world = _World()
    assert world.pool.action is not None
    world.pool.target = target_row(sender_name="Zorblax Quentaro")
    world.pool.action["payload"] = {"body": "Hi Zorblax Quentaro, your order is on its way.", "to": CUSTOMER}
    assert world.send().code is SendCode.SENT
    assert "Zorblax" not in str(world.pool.audits())
    other = _World()
    assert other.pool.action is not None
    other.pool.target = target_row(sender_name="Someone Else")
    other.pool.action["payload"] = {"body": "Hi Zorblax Quentaro, your order is on its way.", "to": CUSTOMER}
    refused_without_sending(other, SendCode.LEAK)


# ---- the passkey ----------------------------------------------------------------------------------------


def test_a_passkey_that_did_not_sign_this_reply_sends_nothing() -> None:
    world = _World(hello=_Hello(signed=None))
    refused_without_sending(world, SendCode.PASSKEY_FAILED)


def test_a_stale_signature_sends_nothing() -> None:
    world = _World(hello=_Hello(signed=NOW - timedelta(hours=1)))
    refused_without_sending(world, SendCode.NOT_ALLOWED)


def test_a_signature_made_a_moment_after_the_request_began_sends() -> None:
    assert _World(hello=_Hello(signed=NOW + timedelta(seconds=1))).send().code is SendCode.SENT


def test_no_windows_hello_sends_nothing() -> None:
    world = _World()
    world.sending._passkeys = None  # no vault or Windows Hello here
    refused_without_sending(world, SendCode.NO_VAULT)


# ---- the tokens and the thread, with the network ---------------------------------------------------------


def test_a_reader_that_is_no_longer_read_only_sends_nothing() -> None:
    world = _World()
    world.provider.answers["fake-refresh-reader"] = grant(frozenset({READ, GMAIL_SEND}))
    refused_without_sending(world, SendCode.READER_SCOPES)


def test_a_refused_reader_refresh_sends_nothing() -> None:
    world = _World()
    world.provider.answers["fake-refresh-reader"] = TokenRefused(400, "invalid_grant")
    refused_without_sending(world, SendCode.READER_REFUSED)


def test_a_missing_reader_token_sends_nothing() -> None:
    world = _World()
    world.slots["oauth_reader"] = None
    refused_without_sending(world, SendCode.READER_REFUSED)


def test_an_unreachable_provider_sends_nothing() -> None:
    world = _World()
    world.provider.answers["fake-refresh-reader"] = NetError(NetErrorCode.TIMEOUT, "slow")
    refused_without_sending(world, SendCode.UNREACHABLE)


def test_a_wider_sender_is_stopped_at_once_its_token_deleted_and_nothing_sent() -> None:
    world = _World()
    world.provider.answers["fake-refresh-sender"] = grant(SENDER_GRANT | {READ})
    refused_without_sending(world, SendCode.SENDER_SCOPES)
    stopped = world.pool.touching("UPDATE agentzaaheen.email_senders SET status")
    assert stopped[0][2][3] == "refused_now_writes"
    deleted = world.pool.touching("DELETE FROM agentzaaheen.sealed_secrets")
    assert [args[3] for _, _, args in deleted] == ["oauth_sender", "oauth_sender_secret"]
    assert "email.sender_stopped" in world.pool.audited()


def test_a_narrower_sender_is_marked_failing_and_keeps_its_token() -> None:
    world = _World()
    world.provider.answers["fake-refresh-sender"] = grant(frozenset({"openid"}))
    refused_without_sending(world, SendCode.SENDER_SCOPES)
    assert world.pool.touching("UPDATE agentzaaheen.email_senders SET status")[0][2][3] == "failing"
    assert world.pool.touching("DELETE FROM agentzaaheen.sealed_secrets") == []


def test_refused_sender_refreshes_are_counted_and_the_third_marks_it_failing() -> None:
    world = _World()
    world.provider.answers["fake-refresh-sender"] = TokenRefused(400, "invalid_grant")
    refused_without_sending(world, SendCode.SENDER_REFUSED)
    assert world.pool.touching("UPDATE agentzaaheen.email_senders SET status") == []
    world.pool.refused = 3
    refused_without_sending(world, SendCode.SENDER_REFUSED)
    assert world.pool.touching("UPDATE agentzaaheen.email_senders SET status")[0][2][3] == "failing"


def test_an_unreachable_sender_refresh_sends_nothing() -> None:
    world = _World()
    world.provider.answers["fake-refresh-sender"] = NetError(NetErrorCode.UNAVAILABLE, "down")
    refused_without_sending(world, SendCode.UNREACHABLE)


@pytest.mark.parametrize(
    ("found", "code"),
    [
        (True, SendCode.ALREADY_ANSWERED),
        (None, SendCode.THREAD_UNREADABLE),
        (NetError(NetErrorCode.SERVER_ERROR, "down"), SendCode.UNREACHABLE),
    ],
)
def test_a_thread_answered_meanwhile_or_unreadable_sends_nothing(found: object, code: SendCode) -> None:
    world = _World()
    world.reads.found = found  # type: ignore[assignment]  # each kind of answer
    refused_without_sending(world, code)


# ---- at most once ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pool_change", "code"),
    [
        ({"approves": False}, SendCode.ALREADY_DECIDED),
    ],
)
def test_a_draft_decided_by_someone_else_meanwhile_is_not_sent(
    pool_change: dict[str, object], code: SendCode
) -> None:
    world = _World()
    for name, value in pool_change.items():
        setattr(world.pool, name, value)
    outcome = world.send()
    assert outcome.code is code
    assert world.sender.sent == []


def test_caps_reached_between_the_check_and_the_approval_are_refused_too() -> None:
    world = _World()
    answers = iter([(0, 0, 0), (0, 0, 1)])  # first the check, then the count under the lock

    def counting(sql: str, original: Any = world.pool.answer) -> object:
        if "count(*) FILTER" in sql:
            return next(answers)
        return original(sql)

    world.pool.answer = counting  # type: ignore[method-assign]  # count differently the second time
    assert world.send().code is SendCode.THREAD_BUSY
    assert world.sender.sent == []


@pytest.mark.parametrize(
    ("answer", "code", "reached", "action"),
    [
        (SendAnswer("failed", "yes", "email.provider_refused"), SendCode.PROVIDER_REFUSED, "yes", "failed"),
        (SendAnswer("maybe", "maybe", "email.no_answer"), SendCode.NO_ANSWER, "maybe", None),
        (SendAnswer("failed", "no", "email.not_sent"), SendCode.NOT_SENT, "no", "failed"),
    ],
)
def test_a_send_that_failed_or_may_have_left_is_written_down_and_never_retried(
    answer: SendAnswer, code: SendCode, reached: str, action: str | None
) -> None:
    world = _World()
    world.sender.answer = answer
    outcome = world.send()
    assert (outcome.code, outcome.reached, outcome.sent) == (code, reached, False)
    assert len(world.sender.sent) == 1  # once, never again by itself
    assert world.pool.audited() == ["email.send_approved", "email.send_failed"]
    finished = world.pool.touching("UPDATE agentzaaheen.actions SET status = $4")
    assert [args[3] for _, _, args in finished] == ([] if action is None else [action])


@pytest.mark.parametrize("error", [NetError(NetErrorCode.BLOCKED, "odd id"), ValueError("no header")])
def test_a_send_refused_before_it_left_is_failed_and_reached_no(error: Exception) -> None:
    world = _World()
    world.sender.answer = error
    outcome = world.send()
    assert (outcome.code, outcome.reached) == (SendCode.NOT_SENT, "no")


# ---- after each read: settle maybes, and the sender's daily check ---------------------------------------


def test_the_reader_settles_a_maybe_it_finds_in_the_thread_as_sent() -> None:
    world = _World()
    maybe = send_row()
    world.pool.unsettled = [maybe]
    world.reads.found = True
    assert run(world.sending.after_read(WORKSPACE, "gmail", SecretStr("fake-access-reader"))) == 1
    moved = world.pool.touching("UPDATE agentzaaheen.email_sends SET state = $4")[0][2]
    assert moved[3:6] == ("sent", "yes", "email.found_in_thread")
    sending_at = maybe["sending_at"]
    assert isinstance(sending_at, datetime)
    assert world.reads.asked[0] == ("fake-access-reader", "thread-1", sending_at - timedelta(minutes=1))
    assert world.pool.audited() == ["email.sent"]


def test_the_reader_settles_a_maybe_it_does_not_find_as_failed_maybe_reached() -> None:
    world = _World()
    world.pool.unsettled = [send_row()]
    world.reads.found = False
    assert run(world.sending.after_read(WORKSPACE, "gmail", SecretStr("fake-access-reader"))) == 1
    moved = world.pool.touching("UPDATE agentzaaheen.email_sends SET state = $4")[0][2]
    assert moved[3:6] == ("failed", "maybe", "email.not_in_thread")
    assert world.pool.audited() == ["email.send_failed"]


@pytest.mark.parametrize("found", [None, NetError(NetErrorCode.TIMEOUT, "slow")])
def test_a_maybe_whose_thread_cannot_be_read_waits(found: object) -> None:
    world = _World()
    world.pool.unsettled = [send_row()]
    world.reads.found = found  # type: ignore[assignment]  # each kind of answer
    assert run(world.sending.after_read(WORKSPACE, "gmail", SecretStr("fake-access-reader"))) == 0
    assert world.pool.touching("UPDATE agentzaaheen.email_sends") == []


def test_a_fresh_maybe_waits_for_the_next_poll_and_a_settled_one_is_not_counted() -> None:
    world = _World()
    world.pool.unsettled = [send_row(sending_at=NOW - timedelta(seconds=30)), send_row(sending_at=None)]
    assert run(world.sending.after_read(WORKSPACE, "gmail", SecretStr("x"))) == 0
    world.pool.unsettled = [send_row()]
    world.pool.moves = False  # settled by someone else meanwhile
    world.reads.found = True
    assert run(world.sending.after_read(WORKSPACE, "gmail", SecretStr("x"))) == 0


def test_after_a_read_with_no_plan_nothing_happens() -> None:
    world = _World()
    world.installed = False
    assert run(world.sending.after_read(WORKSPACE, "gmail", SecretStr("x"))) == 0


def test_the_daily_check_passes_a_sender_still_send_only() -> None:
    world = _World()
    world.pool.sender = sender_row(last_check_at=NOW - timedelta(days=2))
    assert run(world.sending.check_sender(WORKSPACE, "gmail", NOW)) is None
    assert world.pool.touching("UPDATE agentzaaheen.email_senders SET last_check_at")
    assert world.provider.refreshed == ["fake-refresh-sender"]


def test_the_daily_check_stops_a_sender_that_got_wider() -> None:
    world = _World()
    world.pool.sender = sender_row(last_check_at=None, last_check_code=None)
    world.provider.answers["fake-refresh-sender"] = grant(SENDER_GRANT | {READ})
    assert run(world.sending.check_sender(WORKSPACE, "gmail", NOW)) is SendCode.SENDER_SCOPES
    assert (
        world.pool.touching("UPDATE agentzaaheen.email_senders SET status")[0][2][3] == "refused_now_writes"
    )


def test_the_daily_check_runs_once_a_day_and_only_for_a_live_sender() -> None:
    world = _World()
    assert run(world.sending.check_sender(WORKSPACE, "gmail", NOW)) is None  # checked an hour ago
    world.pool.sender = sender_row(status="failing", last_check_at=None, last_check_code=None)
    assert run(world.sending.check_sender(WORKSPACE, "gmail", NOW)) is None
    world.pool.sender = sender_row(last_check_at=None, last_check_code=None)
    world.pool.connection = None
    assert run(world.sending.check_sender(WORKSPACE, "gmail", NOW)) is None
    world.installed = False
    assert run(world.sending.check_sender(WORKSPACE, "gmail", NOW)) is None
    assert world.provider.refreshed == []


# ---- the page ---------------------------------------------------------------------------------------------


def test_the_page_shows_senders_and_sends_to_approvers_only() -> None:
    world = _World()
    world.pool.recent = [
        send_row(),
        send_row(state="sending", reached=None, code=None),
        send_row(state="approved", sending_at=None, reached=None, code=None),
        send_row(state="sent", reached="yes", code="email.sent", finished_at=NOW, provider_ref="sent-1"),
        send_row(state="failed", reached="no", code="email.made_up", finished_at=NOW),
    ]
    page = run(world.sending.page(WORKSPACE, OWNER))
    assert page.may_read
    assert page.senders == {"gmail": True}
    assert [view.state for view in page.sends] == ["maybe", "sending", "approved", "sent", "failed"]
    assert page.sends[0].says == SAYS[SendCode.NO_ANSWER]
    assert page.sends[1].says == "Being sent."
    assert page.sends[2].says == "Approved."
    assert page.sends[3].says == "Sent."
    assert page.sends[4].says == "Sending or checking."
    hidden = run(world.sending.page(WORKSPACE, MEMBER))
    assert (hidden.may_read, hidden.senders, hidden.sends) == (False, {}, ())


def test_every_code_has_plain_words() -> None:
    assert set(SAYS) == set(SendCode)
    for words in SAYS.values():
        assert words[:1].isupper()
        assert words.endswith(".")


# ---- shared mailboxes (ADR-SEC-020) ---------------------------------------------------------------------


def _outlook_world() -> _World:
    world = _World(kind="microsoft")
    world.pool.target = target_row(internet_message_id=None)
    world.pool.connection = connection_row(settings={"client_id": CLIENT_ID, "tenant": "common"})
    world.provider.answers["fake-refresh-sender"] = grant(
        frozenset({"Mail.Send", "User.Read", "offline_access"})
    )
    reader = frozenset({"Mail.Read", "User.Read"})
    world.plan = SendPlan(
        "gmail", "microsoft", reader, world.provider, world.reads, world.sender,
        tenants=lambda _t: world.provider, shared_scopes=frozenset({"Mail.Read.Shared"}),
    )  # fmt: skip
    return world


HELP = "help@example.com"  # a made-up shared mailbox
SHARED_SENDER = frozenset({"Mail.Send", "User.Read", "offline_access", "Mail.Send.Shared"})


def shared_row(address: str = HELP) -> dict[str, object]:
    return {
        "connector": "gmail", "address": address, "since": NOW - timedelta(days=1), "sync_cursor": None,
        "last_poll_at": NOW, "last_poll_code": "email.read_ok", "added_by": OWNER.actor,
        "added_at": NOW - timedelta(days=1),
    }  # fmt: skip


def _replying_world() -> _World:
    """An Outlook connection reading shared mailboxes whose sender may reply from them (amendment b)."""
    world = _outlook_world()
    world.pool.target = target_row(internet_message_id=None, mailbox=HELP)
    world.pool.mailbox = mailbox_row(shared_read=True)
    world.pool.sender = sender_row(shared_send=True)
    world.pool.shared = [shared_row()]
    world.provider.answers["fake-refresh-reader"] = grant(
        frozenset({"Mail.Read", "User.Read", "Mail.Read.Shared"})
    )
    world.provider.answers["fake-refresh-sender"] = grant(SHARED_SENDER)
    return world


def test_a_reply_to_a_shared_mailbox_goes_from_that_mailbox_signed_and_audited() -> None:
    world = _replying_world()
    outcome = world.send()
    assert outcome.code is SendCode.SENT
    [(_token, reply)] = world.sender.sent
    assert reply.mailbox == HELP  # the recorded one, never chosen by a request, the model or the draft
    assert reply.sender == MAILBOX  # the signed-in mailbox holds the Send As
    digest = content_hash(CUSTOMER, "Re: Your order", BODY, "thread-1", HELP)
    assert digest != content_hash(
        CUSTOMER, "Re: Your order", BODY, "thread-1"
    )  # the passkey signs the mailbox
    assert world.hello.purposes == [send_purpose(world.action_id, digest)]
    assert world.reads.mailboxes == [HELP]  # "already answered?" looks in that mailbox's Sent Items
    approved = world.pool.audits()[0]
    assert mailbox_ref(HELP) in str(approved)  # the sending mailbox, in the send's audit entry, as a hash
    assert HELP not in str(world.pool.audits())  # the audit log never holds an address
    assert CUSTOMER not in str(world.pool.audits())
    assert world.pool.audited() == ["email.send_approved", "email.sent"]


def test_a_draft_cannot_name_another_sender() -> None:
    world = _replying_world()
    world.pool.action = action_row(payload={"body": BODY, "to": CUSTOMER, "from": "boss@example.com",
                                            "mailbox": "other@example.com"})  # fmt: skip
    assert world.send().code is SendCode.SENT
    [(_token, reply)] = world.sender.sent
    assert (reply.sender, reply.mailbox) == (MAILBOX, HELP)


def test_a_reply_to_a_shared_mailbox_without_the_send_choice_is_refused_before_any_network_call() -> None:
    world = _replying_world()
    world.pool.sender = sender_row(shared_send=False)
    refused_without_sending(world, SendCode.SHARED_SEND_OFF)
    assert world.provider.refreshed == []  # no token was even refreshed
    assert world.reads.asked == []
    with pytest.raises(PasskeyError) as caught:
        run(world.sending.options(WORKSPACE, world.action_id, OWNER))
    assert caught.value.code == SendCode.SHARED_SEND_OFF.value
    assert world.hello.purposes == []


def test_a_shared_mailbox_no_longer_listed_is_refused() -> None:
    world = _replying_world()
    world.pool.shared = [shared_row("sales@example.com")]
    refused_without_sending(world, SendCode.SHARED_NOT_LISTED)
    assert world.provider.refreshed == []


def test_a_shared_mailbox_removed_while_the_passkey_was_asked_is_refused_at_the_moment_of_sending() -> None:
    world = _replying_world()
    calls = {"listed": 0}
    original = world.pool.answer

    def removed_late(sql: str) -> object:
        if "FROM agentzaaheen.email_shared_mailboxes" in sql:
            calls["listed"] += 1
            return [shared_row()] if calls["listed"] == 1 else []
        return original(sql)

    world.pool.answer = removed_late  # type: ignore[method-assign]  # the owner removed it meanwhile
    refused_without_sending(world, SendCode.SHARED_NOT_LISTED)
    assert calls["listed"] == 2  # checked again after the tokens and the thread, just before the send


def test_a_provider_without_shared_mailboxes_never_replies_from_one() -> None:
    world = _World()  # Gmail
    world.pool.target = target_row(mailbox=HELP)
    world.pool.sender = sender_row(shared_send=True)
    world.pool.shared = [shared_row()]
    refused_without_sending(world, SendCode.SHARED_MAILBOX)
    assert "shared mailbox" in SAYS[SendCode.SHARED_MAILBOX]


@pytest.mark.parametrize(
    ("shared_send", "sender", "status"),
    [
        # never asked for Mail.Send.Shared and now holds it: one too many, stopped at once, token deleted
        (False, SHARED_SENDER, "refused_now_writes"),
        # asked for it and no longer holds it: missing, marked failing
        (True, frozenset({"Mail.Send", "User.Read", "offline_access"}), "failing"),
    ],
)
def test_a_sender_grant_that_is_not_exactly_its_set_stops_the_send(
    shared_send: bool, sender: frozenset[str], status: str
) -> None:
    world = _outlook_world()
    world.pool.sender = sender_row(shared_send=shared_send)
    world.provider.answers["fake-refresh-reader"] = grant(frozenset({"Mail.Read", "User.Read"}))
    world.provider.answers["fake-refresh-sender"] = grant(sender)
    refused_without_sending(world, SendCode.SENDER_SCOPES)
    assert world.pool.touching("UPDATE agentzaaheen.email_senders SET status")[0][2][3] == status


def test_an_opted_in_sender_still_sends_from_the_connected_mailbox() -> None:
    world = _replying_world()
    world.pool.target = target_row(internet_message_id=None)  # an email of the connected mailbox itself
    assert world.send().code is SendCode.SENT
    [(_token, reply)] = world.sender.sent
    assert reply.mailbox is None
    assert world.reads.mailboxes == [None]


def test_microsoft_refusing_send_as_is_written_down_plainly_and_never_retried() -> None:
    world = _replying_world()
    world.sender.answer = SendAnswer("failed", "yes", SendCode.SHARED_SEND_AS.value)
    outcome = world.send()
    assert outcome.code is SendCode.SHARED_SEND_AS
    assert "Send As in the Exchange admin centre" in outcome.says
    assert outcome.says.startswith(
        "Microsoft refused: the signed-in person may not send as this shared mailbox"
    )
    assert len(world.sender.sent) == 1
    assert world.pool.audited() == ["email.send_approved", "email.send_failed"]


def test_a_maybe_from_a_shared_mailbox_is_looked_for_in_that_mailbox() -> None:
    world = _replying_world()
    world.pool.unsettled = [send_row()]
    world.reads.found = True
    assert run(world.sending.after_read(WORKSPACE, "gmail", SecretStr("fake-access-reader"))) == 1
    assert world.reads.mailboxes == [HELP]
    world.pool.target = None  # the email is gone: looked for in the connected mailbox
    world.pool.unsettled = [send_row()]
    assert run(world.sending.after_read(WORKSPACE, "gmail", SecretStr("fake-access-reader"))) == 1
    assert world.reads.mailboxes == [HELP, None]


def test_the_daily_check_judges_an_opted_in_sender_with_its_own_set() -> None:
    world = _replying_world()
    world.pool.sender = sender_row(shared_send=True, last_check_at=None, last_check_code=None)
    assert run(world.sending.check_sender(WORKSPACE, "gmail", NOW)) is None
    world.pool.sender = sender_row(shared_send=False, last_check_at=None, last_check_code=None)
    assert run(world.sending.check_sender(WORKSPACE, "gmail", NOW)) is SendCode.SENDER_SCOPES


def test_the_page_says_which_senders_may_reply_from_shared_mailboxes() -> None:
    world = _replying_world()
    page = run(world.sending.page(WORKSPACE, OWNER))
    assert (page.senders, page.shared_senders) == ({"gmail": True}, {"gmail": True})
    world.pool.sender = sender_row(shared_send=True, status="failing")
    page = run(world.sending.page(WORKSPACE, OWNER))
    assert (page.senders, page.shared_senders) == ({"gmail": False}, {"gmail": False})


def test_an_opted_in_reader_sends_when_its_grant_is_exactly_its_set() -> None:
    world = _outlook_world()
    world.pool.mailbox = mailbox_row(shared_read=True)
    world.provider.answers["fake-refresh-reader"] = grant(
        frozenset({"Mail.Read", "User.Read", "Mail.Read.Shared"})
    )
    assert world.send().code is SendCode.SENT


@pytest.mark.parametrize(
    ("opted_in", "reader"),
    [
        (False, frozenset({"Mail.Read", "User.Read", "Mail.Read.Shared"})),  # never asked for it
        (True, frozenset({"Mail.Read", "User.Read"})),  # asked for it, no longer holds it
    ],
)
def test_a_reader_grant_that_is_not_exactly_its_set_stops_the_send(
    opted_in: bool, reader: frozenset[str]
) -> None:
    world = _outlook_world()
    world.pool.mailbox = mailbox_row(shared_read=opted_in)
    world.provider.answers["fake-refresh-reader"] = grant(reader)
    refused_without_sending(world, SendCode.READER_SCOPES)
