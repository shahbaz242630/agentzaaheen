"""Shared mailboxes of an Outlook connection (ADR-SEC-020): the owner's opt-in, and the owner's list.

The stand-in pool, Microsoft, sealer and Windows Hello of the connect tests (``test_policy_email_connect`` and
``test_policy_email_outlook``); a stand-in Graph that notes which mailbox each probe named. No database, no
network. Every address is example.com and made up here; every token and secret is made up at run time.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import AttemptLimiter, Principal, Role
from agentzaaheen.core.policy.access import Channel
from agentzaaheen.core.policy.email_connect import (
    MICROSOFT_SAYS,
    SAYS,
    OAuthControl,
    OAuthOutcome,
    OAuthPlan,
    OAuthProvider,
    OAuthStates,
    OAuthVerdict,
    oauth_purpose,
)
from agentzaaheen.core.policy.email_shared import (
    ADDED_ACTION,
    REMOVED_ACTION,
    SharedMailboxes,
    SharedVerdict,
    shared_purpose,
)
from agentzaaheen.core.policy.email_shared import SAYS as SHARED_SAYS
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk.email import TokenAnswer, TokenGrant, TokenRefused
from agentzaaheen.core.store import Database, SlotKey
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.unit.test_policy_email_connect import (
    ACCESS,
    BINDING,
    CODE,
    NOW,
    REDIRECT,
    REFRESH,
    SIGNED,
    TENANT,
    WORKSPACE,
    _codes,
    _Google,
    _Hello,
    _Pool,
    _row,
    _Sealer,
    _Setup,
    run,
)
from tests.unit.test_policy_email_connect import CLIENT_ID as GMAIL_CLIENT_ID
from tests.unit.test_policy_email_outlook import CLIENT_ID, MAIL_READ, SECRET, USER_READ, _Facts

SHARED_READ = "https://graph.microsoft.com/Mail.Read.Shared"
SPEC = ConnectSpec.model_validate(
    {
        "display_name": "Outlook",
        "applies_to": "any",
        "key_format": "oauth",
        "oauth": {
            "provider": "microsoft",
            "reader_scopes": [MAIL_READ, USER_READ, "offline_access"],
            "shared_scopes": [SHARED_READ],
        },
        "guide": {"steps": ["Register an app."], "deep_link": "https://entra.example.com/apps"},
        "cards": ["email"],
        "reread": "5m",
    }
)
# The same service with no shared-mailbox choice in its manifest.
UNSHARED = ConnectSpec.model_validate(
    {**SPEC.model_dump(), "oauth": {"provider": "microsoft", "reader_scopes": [MAIL_READ, USER_READ]}}
)
HELP = "help@example.com"
MAILBOX = "support@example.com"
ROTATED = SecretStr("fake-rotated-" + "n" * 20)


def grant(*scopes: str, refresh: SecretStr | None = REFRESH) -> TokenGrant:
    return TokenGrant(access_token=ACCESS, scopes=frozenset(scopes), refresh_token=refresh)


WITH_SHARED = grant("Mail.Read", "User.Read", "Mail.Read.Shared", "offline_access", "openid")
WITHOUT_SHARED = grant("Mail.Read", "User.Read", "offline_access")


class _Graph:
    """Graph's profile and probe: notes each probe's mailbox; ``refuse`` answers a probe with an error."""

    def __init__(self, refuse: Exception | None = None) -> None:
        self.refuse = refuse
        self.probed: list[str | None] = []

    async def profile(self, token: SecretStr) -> _Facts:
        return _Facts(MAILBOX)

    async def any_message(self, token: SecretStr, *, mailbox: str | None = None) -> int:
        self.probed.append(mailbox)
        if self.refuse is not None:
            raise self.refuse
        return 1


# ---- the owner's opt-in when connecting -----------------------------------------------------------------


class _Connect:
    def __init__(self, answer: TokenAnswer = WITH_SHARED, spec: ConnectSpec = SPEC) -> None:
        self.pool = _Pool()
        self.answer = answer
        self.directories: dict[str, _Google] = {}
        self.hello = _Hello()
        plan = OAuthPlan("outlook", spec, _Google(answer, revokes=False), _Graph(), tenants=self._directory)

        async def opener(slot: SlotKey) -> SecretStr | None:  # pragma: no cover - not opened here
            return REFRESH

        self.control = OAuthControl(
            Database(self.pool),  # type: ignore[arg-type]  # a stand-in pool: no database needed
            TENANT, WORKSPACE, project="shop", plans=lambda name: plan if name == "outlook" else None,
            states=OAuthStates(), limiter=AttemptLimiter(), sealer=_Sealer(), passkeys=self.hello,
            opener=opener,
        )  # fmt: skip

    def _directory(self, tenant: str) -> OAuthProvider:
        return self.directories.setdefault(tenant, _Google(self.answer, revokes=False))

    def start(self, *, shared: bool, principal: Any = OWNER) -> OAuthOutcome:
        return run(self.control.start("outlook", CLIENT_ID, SECRET, SIGNED, principal=principal,
                                      channel=Channel.DASHBOARD, now=NOW, redirect_uri=REDIRECT,
                                      binding=BINDING, shared=shared))  # fmt: skip

    def finish(self, *, shared: bool) -> OAuthOutcome:
        assert self.start(shared=shared).verdict is OAuthVerdict.STARTED
        state = str(self.directories["common"].urls[-1]["state"])
        return run(self.control.finish(state, CODE, None, principal=OWNER, channel=Channel.DASHBOARD,
                                       now=NOW + timedelta(minutes=2), binding=BINDING))  # fmt: skip

    def mailbox_start(self) -> tuple[object, ...]:
        [(_, _, args)] = [c for c in self.pool.touching("email_mailboxes") if "INSERT" in c[1]]
        return args


def test_the_owners_tick_asks_for_mail_read_shared_and_signs_the_choice() -> None:
    connect = _Connect()
    assert connect.start(shared=True).verdict is OAuthVerdict.STARTED
    [asked] = connect.directories["common"].urls
    assert asked["scopes"] == {MAIL_READ, USER_READ, "offline_access", SHARED_READ}
    purpose = oauth_purpose(WORKSPACE, "outlook", CLIENT_ID, SECRET, "common", shared=True)
    assert connect.hello.purposes == [purpose]
    assert purpose.endswith(":shared")
    assert purpose != oauth_purpose(WORKSPACE, "outlook", CLIENT_ID, SECRET, "common")


def test_without_the_tick_the_sign_in_asks_for_the_reader_scopes_alone() -> None:
    connect = _Connect(WITHOUT_SHARED)
    assert connect.start(shared=False).verdict is OAuthVerdict.STARTED
    [asked] = connect.directories["common"].urls
    assert asked["scopes"] == {MAIL_READ, USER_READ, "offline_access"}


def test_only_the_owner_may_tick_it_and_an_admin_still_connects_without() -> None:
    connect = _Connect()
    refused = connect.start(shared=True, principal=ADMIN)
    assert refused.verdict is OAuthVerdict.NOT_ALLOWED
    assert connect.hello.purposes == []
    assert connect.directories == {}
    assert connect.start(shared=False, principal=ADMIN).verdict is OAuthVerdict.STARTED


def test_a_service_with_no_such_choice_refuses_the_tick_before_anything_is_signed() -> None:
    setup = _Setup()
    outcome = setup.start(shared=True)
    assert outcome.verdict is OAuthVerdict.SHARED_NOT_OFFERED
    assert outcome.says == SAYS[OAuthVerdict.SHARED_NOT_OFFERED]
    assert setup.hello.purposes == []
    with pytest.raises(PasskeyError) as caught:
        run(setup.control.start_options("gmail", GMAIL_CLIENT_ID, SECRET, shared=True))
    assert caught.value.code == OAuthVerdict.SHARED_NOT_OFFERED.value


def test_the_options_sign_the_choice_too() -> None:
    connect = _Connect()
    run(connect.control.start_options("outlook", CLIENT_ID, SECRET, shared=True))
    assert connect.hello.purposes == [
        oauth_purpose(WORKSPACE, "outlook", CLIENT_ID, SECRET, "common", shared=True)
    ]


def test_an_opted_in_grant_with_the_permission_is_kept_and_the_mailbox_remembers_the_choice() -> None:
    connect = _Connect(WITH_SHARED)
    assert connect.finish(shared=True).verdict is OAuthVerdict.DONE
    assert connect.mailbox_start()[-1] is True
    forgotten = [
        c for c in connect.pool.statements() if "DELETE FROM agentzaaheen.email_shared_mailboxes" in c[1]
    ]
    assert len(forgotten) == 1  # a new sign-in proves each shared mailbox again


def test_an_opted_in_grant_without_the_permission_is_refused_as_missing() -> None:
    connect = _Connect(WITHOUT_SHARED)
    outcome = connect.finish(shared=True)
    assert outcome.verdict is OAuthVerdict.SCOPES_MISSING
    assert "Mail.Read.Shared" in outcome.says
    assert connect.pool.touching("email_mailboxes") == []


def test_a_grant_with_the_permission_nobody_ticked_is_refused_as_more_than_asked() -> None:
    connect = _Connect(WITH_SHARED)
    outcome = connect.finish(shared=False)
    assert outcome.verdict is OAuthVerdict.SCOPES_EXTRA
    assert outcome.says == MICROSOFT_SAYS[OAuthVerdict.SCOPES_EXTRA]
    assert "Also read shared mailboxes" in outcome.says
    assert connect.pool.touching("email_mailboxes") == []


def test_a_plain_grant_without_the_tick_connects_as_before() -> None:
    connect = _Connect(WITHOUT_SHARED)
    assert connect.finish(shared=False).verdict is OAuthVerdict.DONE
    assert connect.mailbox_start()[-1] is False


# ---- the owner's list -------------------------------------------------------------------------------------


def _mailbox(shared_read: bool = True) -> dict[str, object]:
    return {"connector": "outlook", "address": MAILBOX, "since": NOW - timedelta(days=3), "history_id": None,
            "last_poll_at": None, "last_poll_code": None, "refresh_failures": 0, "sync_cursor": None,
            "shared_read": shared_read}  # fmt: skip


def _listed(address: str, at: datetime = NOW) -> dict[str, object]:
    return {
        "connector": "outlook", "address": address, "since": at, "sync_cursor": None, "last_poll_at": None,
        "last_poll_code": None, "added_by": OWNER.actor, "added_at": at,
    }  # fmt: skip


class _ListPool(_Pool):
    """One Outlook connection here, its mailbox, and its shared mailboxes."""

    def __init__(self, *, mailbox: dict[str, object] | None, row: dict[str, object] | None) -> None:
        super().__init__(row, mailbox)
        self.listed: list[dict[str, object]] = []
        self.sender: dict[str, object] | None = None  # the connection's sender (ADR-SEC-002 amendment b)

    def answer(self, sql: str) -> object:  # noqa: PLR0911  # one answer per kind of statement
        if "SELECT shared_read FROM agentzaaheen.email_mailboxes" in sql:
            return None if self.mailbox is None else self.mailbox["shared_read"]
        if "count(*) FROM agentzaaheen.email_shared_mailboxes" in sql:
            return len(self.listed)
        if "INSERT INTO agentzaaheen.email_shared_mailboxes" in sql:
            return HELP
        if "DELETE FROM agentzaaheen.email_shared_mailboxes" in sql:
            return HELP if any(r["address"] == HELP for r in self.listed) else None
        if "FROM agentzaaheen.email_shared_mailboxes" in sql:
            return self.listed
        if "FROM agentzaaheen.email_senders" in sql:
            return self.sender
        if "UPDATE agentzaaheen.sealed_secrets" in sql:
            return "oauth_reader"
        return super().answer(sql)


class _Microsoft:
    def __init__(self, answer: TokenAnswer | Exception) -> None:
        self.answer = answer
        self.refreshed = 0

    def authorize_url(self, **_: Any) -> str:  # pragma: no cover - not used here
        raise NotImplementedError

    async def exchange(self, **_: Any) -> TokenAnswer:  # pragma: no cover - not used here
        raise NotImplementedError

    async def refresh(
        self, *, client_id: str, client_secret: SecretStr, refresh_token: SecretStr
    ) -> TokenAnswer:
        assert (client_id, refresh_token) == (CLIENT_ID, REFRESH)
        self.refreshed += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def revoke(self, token: SecretStr) -> bool:  # pragma: no cover - not used here
        return False


class _List:
    def __init__(  # each stand-in, named
        self,
        *,
        answer: TokenAnswer | Exception = WITH_SHARED,
        mailbox: dict[str, object] | None = None,
        status: str = "live",
        graph: _Graph | None = None,
        spec: ConnectSpec = SPEC,
        opened: SecretStr | None = REFRESH,
    ) -> None:
        row = _row(status, "outlook")
        row["settings"] = {"client_id": CLIENT_ID, "tenant": "common"}
        self.pool = _ListPool(mailbox=_mailbox() if mailbox is None else mailbox, row=row)
        self.microsoft = _Microsoft(answer)
        self.graph = graph or _Graph()
        self.hello = _Hello()
        self.sealer = _Sealer()
        plan = OAuthPlan("outlook", spec, self.microsoft, self.graph, tenants=lambda _t: self.microsoft)

        async def opener(slot: SlotKey) -> SecretStr | None:
            return opened

        self.shared = SharedMailboxes(
            Database(self.pool),  # type: ignore[arg-type]  # a stand-in pool: no database needed
            TENANT, plans=lambda name: plan if name == "outlook" else None, connectors=("gmail", "outlook"),
            passkeys=self.hello, opener=opener, sealer=self.sealer, clock=lambda: NOW,
        )  # fmt: skip

    def add(self, address: str = HELP, *, principal: Any = OWNER, credential: Any = SIGNED) -> SharedVerdict:
        outcome = run(self.shared.add(WORKSPACE, "outlook", address, credential, principal=principal))
        assert outcome.says == SHARED_SAYS[outcome.verdict]
        return outcome.verdict

    def remove(
        self, address: str = HELP, *, principal: Any = OWNER, credential: Any = SIGNED
    ) -> SharedVerdict:
        return run(self.shared.remove(WORKSPACE, "outlook", address, credential, principal=principal)).verdict

    def inserted(self) -> list[tuple[object, ...]]:
        return [args for _, sql, args in self.pool.touching("email_shared_mailboxes") if "INSERT" in sql]


def test_the_owner_adds_a_shared_mailbox_once_one_read_proved_access() -> None:
    kept = _List()
    assert kept.add("  Help@Example.com ") is SharedVerdict.ADDED
    assert kept.hello.purposes == [shared_purpose(WORKSPACE, "outlook", "add", HELP)]
    assert HELP not in kept.hello.purposes[0]  # the address is hashed in what Windows Hello signs
    assert kept.graph.probed == [HELP]
    [args] = kept.inserted()
    assert args[:4] == (TENANT, WORKSPACE, "outlook", HELP)
    assert args[5:] == (OWNER.actor, NOW, None)  # this Graph gives no display name: the address alone
    [audit] = kept.pool.audits()
    assert ADDED_ACTION in audit
    assert _codes(kept.pool) == [SharedVerdict.ADDED.value]
    assert HELP not in str(audit)  # the audit log never holds an address: a short hash names it
    assert shared_purpose(WORKSPACE, "outlook", "add", HELP).rsplit(":", 1)[1] in str(audit)


class _NamedGraph(_Graph):
    """Graph that also gives a shared mailbox's display name (or refuses that one read)."""

    def __init__(self, name: str | None, refuse_name: Exception | None = None) -> None:
        super().__init__()
        self.name = name
        self.refuse_name = refuse_name
        self.named: list[tuple[SecretStr, str]] = []

    async def shared_name(self, token: SecretStr, *, mailbox: str) -> str | None:
        self.named.append((token, mailbox))
        if self.refuse_name is not None:
            raise self.refuse_name
        return self.name


def test_an_added_shared_mailbox_keeps_its_display_name_read_with_the_proving_token() -> None:
    graph = _NamedGraph("Help Desk Team")
    kept = _List(graph=graph)
    assert kept.add() is SharedVerdict.ADDED
    assert graph.named == [(ACCESS, HELP)]
    [args] = kept.inserted()
    assert args[-1] == "Help Desk Team"


def test_a_display_name_that_cannot_be_read_never_stops_the_add() -> None:
    graph = _NamedGraph(None, refuse_name=NetError(NetErrorCode.SERVER_ERROR, "down", status=503))
    kept = _List(graph=graph)
    assert kept.add() is SharedVerdict.ADDED
    [args] = kept.inserted()
    assert args[-1] is None


def test_a_rotated_refresh_token_from_the_proof_is_kept() -> None:
    kept = _List(answer=grant("Mail.Read", "User.Read", "Mail.Read.Shared", refresh=ROTATED))
    assert kept.add() is SharedVerdict.ADDED
    [(slot, secret, _, access)] = kept.sealer.sealed
    assert (slot.name, secret, access) == ("oauth_reader", ROTATED.get_secret_value(), "read_only")


def test_without_a_signature_it_asks_for_windows_hello_and_writes_nothing() -> None:
    kept = _List()
    assert kept.add(credential=None) is SharedVerdict.NEEDS_PASSKEY
    assert kept.graph.probed == []
    assert kept.pool.audits() == []


@pytest.mark.parametrize("principal", [ADMIN, MEMBER])
def test_only_the_owner_adds_or_removes_one(principal: Any) -> None:
    kept = _List()
    assert kept.add(principal=principal) is SharedVerdict.NOT_ALLOWED
    assert kept.remove(principal=principal) is SharedVerdict.NOT_ALLOWED
    assert kept.hello.purposes == []
    assert kept.graph.probed == []
    assert _codes(kept.pool) == [SharedVerdict.NOT_ALLOWED.value] * 2


def test_a_failed_signature_changes_nothing() -> None:
    kept = _List()
    kept.hello.signed = None
    assert kept.add() is SharedVerdict.PASSKEY_FAILED
    assert kept.graph.probed == []
    assert kept.inserted() == []


@pytest.mark.parametrize(
    ("setup", "address", "verdict"),
    [
        ({}, "not an address", SharedVerdict.BAD_ADDRESS),
        ({}, "help@example.com/../me", SharedVerdict.BAD_ADDRESS),
        ({}, MAILBOX, SharedVerdict.OWN_MAILBOX),
        ({"mailbox": _mailbox(shared_read=False)}, HELP, SharedVerdict.NOT_OPTED_IN),
        ({"status": "failing"}, HELP, SharedVerdict.NOT_CONNECTED),
        ({"spec": UNSHARED}, HELP, SharedVerdict.NOT_OFFERED),
    ],
)  # fmt: skip
def test_an_add_that_breaks_a_rule_is_refused_before_any_passkey_or_read(
    setup: dict[str, Any], address: str, verdict: SharedVerdict
) -> None:
    kept = _List(**setup)
    assert kept.add(address) is verdict
    assert kept.hello.purposes == []
    assert kept.graph.probed == []
    assert kept.inserted() == []
    with pytest.raises(PasskeyError) as caught:
        run(kept.shared.options(WORKSPACE, "outlook", address, "add", OWNER))
    assert caught.value.code == verdict.value


def test_a_listed_one_or_one_too_many_is_refused() -> None:
    kept = _List()
    kept.pool.listed = [_listed(HELP)]
    assert kept.add() is SharedVerdict.ALREADY
    kept.pool.listed = [_listed(f"box{n}@example.com") for n in range(10)]
    assert kept.add() is SharedVerdict.TOO_MANY
    assert kept.graph.probed == []


@pytest.mark.parametrize(
    ("refuse", "verdict"),
    [
        (NetError(NetErrorCode.AUTH, "Graph refused", status=403), SharedVerdict.NO_ACCESS),
        (NetError(NetErrorCode.CLIENT_ERROR, "Graph refused", status=404), SharedVerdict.NO_ACCESS),
        (NetError(NetErrorCode.SERVER_ERROR, "Graph failed", status=503), SharedVerdict.UNREACHABLE),
        (NetError(NetErrorCode.TIMEOUT, "slow"), SharedVerdict.UNREACHABLE),
    ],
)
def test_a_mailbox_the_account_cannot_open_is_never_added(refuse: Exception, verdict: SharedVerdict) -> None:
    kept = _List(graph=_Graph(refuse=refuse))
    assert kept.add() is verdict
    assert kept.graph.probed == [HELP]
    assert kept.inserted() == []
    assert _codes(kept.pool) == [verdict.value]
    if verdict is SharedVerdict.NO_ACCESS:
        assert "Full Access" in SHARED_SAYS[verdict]
        assert "Also read shared mailboxes" in SHARED_SAYS[verdict]


@pytest.mark.parametrize(
    ("setup", "verdict"),
    [
        ({"answer": WITHOUT_SHARED}, SharedVerdict.RECONNECT),  # no longer holds the permission
        ({"answer": TokenRefused(400, "invalid_grant")}, SharedVerdict.RECONNECT),
        ({"answer": NetError(NetErrorCode.UNAVAILABLE, "down")}, SharedVerdict.UNREACHABLE),
        ({"opened": None}, SharedVerdict.RECONNECT),  # the tokens will not open
    ],
)
def test_the_proof_needs_a_fresh_token_that_is_still_exactly_the_opted_in_set(
    setup: dict[str, Any], verdict: SharedVerdict
) -> None:
    kept = _List(**setup)
    assert kept.add() is verdict
    assert kept.graph.probed == []
    assert kept.inserted() == []


def test_the_owner_removes_one_and_its_reads_stop_at_once() -> None:
    kept = _List()
    kept.pool.listed = [_listed(HELP)]
    assert kept.remove() is SharedVerdict.REMOVED
    assert kept.hello.purposes == [shared_purpose(WORKSPACE, "outlook", "remove", HELP)]
    [deleted] = [args for _, sql, args in kept.pool.touching("email_shared_mailboxes") if "DELETE" in sql]
    assert deleted == (TENANT, WORKSPACE, "outlook", HELP)
    assert _codes(kept.pool) == [SharedVerdict.REMOVED.value]
    [audit] = kept.pool.audits()
    assert REMOVED_ACTION in audit
    assert kept.graph.probed == []  # removing reads nothing


def test_removing_one_not_listed_says_so_and_is_audited() -> None:
    kept = _List()
    assert kept.remove() is SharedVerdict.NOT_LISTED
    assert _codes(kept.pool) == [SharedVerdict.NOT_LISTED.value]
    assert kept.remove("odd address") is SharedVerdict.BAD_ADDRESS


def test_removing_works_even_after_the_connection_stopped() -> None:
    kept = _List(status="disconnected", mailbox=_mailbox(shared_read=False))
    kept.pool.listed = [_listed(HELP)]
    assert kept.remove() is SharedVerdict.REMOVED


def test_the_options_sign_exactly_one_change() -> None:
    kept = _List()
    assert run(kept.shared.options(WORKSPACE, "outlook", HELP, "remove", OWNER)) == {"challenge": "x"}
    assert kept.hello.purposes == [shared_purpose(WORKSPACE, "outlook", "remove", HELP)]
    assert shared_purpose(WORKSPACE, "outlook", "add", HELP) != shared_purpose(
        WORKSPACE, "outlook", "remove", HELP
    )
    kept.shared._passkeys = None
    with pytest.raises(PasskeyError) as caught:
        run(kept.shared.options(WORKSPACE, "outlook", HELP, "add", OWNER))
    assert caught.value.code == SharedVerdict.NO_VAULT.value
    assert (
        run(kept.shared.add(WORKSPACE, "outlook", HELP, SIGNED, principal=OWNER)).verdict
        is SharedVerdict.NO_VAULT
    )


def test_the_page_lists_each_outlook_connection_for_owners_and_admins_only() -> None:
    kept = _List()
    kept.pool.listed = [_listed(HELP) | {"last_poll_at": NOW, "last_poll_code": "net.auth"}]
    page = run(kept.shared.page(WORKSPACE, OWNER))
    assert (page.may_read, page.may_change, page.limit) == (True, True, 10)
    [connection] = page.connections  # Gmail has no such choice: not listed
    assert (connection.connector, connection.address, connection.opted_in, connection.live) == (
        "outlook", MAILBOX, True, True,
    )  # fmt: skip
    [box] = connection.mailboxes
    assert (box.address, box.last_poll_code, box.display_name) == (HELP, "net.auth", None)
    kept.pool.listed = [_listed(HELP) | {"display_name": "Help Desk Team"}]
    [named] = run(kept.shared.page(WORKSPACE, OWNER)).connections[0].mailboxes
    assert named.display_name == "Help Desk Team"
    admin = run(kept.shared.page(WORKSPACE, ADMIN))
    assert (admin.may_read, admin.may_change) == (True, False)
    member = run(kept.shared.page(WORKSPACE, MEMBER))
    assert (member.may_read, member.connections) == (False, ())


@pytest.mark.parametrize(
    ("status", "shared_send", "replies"),
    [("live", True, True), ("live", False, False), ("failing", True, False)],
)
def test_the_page_says_whether_replies_go_from_the_shared_mailboxes(
    status: str, shared_send: bool, replies: bool
) -> None:
    kept = _List()
    kept.pool.sender = {
        "connector": "outlook", "address": MAILBOX, "status": status, "connected_by": OWNER.actor,
        "connected_at": NOW, "changed_by": OWNER.actor, "changed_at": NOW, "last_check_at": NOW,
        "last_check_code": "email.sender_ok", "refresh_failures": 0, "shared_send": shared_send,
    }  # fmt: skip
    [connection] = run(kept.shared.page(WORKSPACE, OWNER)).connections
    assert connection.replies is replies
    kept.pool.sender = None
    [connection] = run(kept.shared.page(WORKSPACE, OWNER)).connections
    assert connection.replies is False


def test_the_page_skips_a_removed_connection_and_one_with_no_mailbox() -> None:
    kept = _List(status="removed")
    assert run(kept.shared.page(WORKSPACE, OWNER)).connections == ()
    kept = _List()
    kept.pool.mailbox = None
    [connection] = run(kept.shared.page(WORKSPACE, OWNER)).connections
    assert (connection.address, connection.opted_in, connection.mailboxes) == (None, False, ())


def test_a_signature_too_old_to_count_changes_nothing_either_way() -> None:
    kept = _List()
    kept.pool.listed = [_listed(HELP)]
    kept.hello.signed = NOW - timedelta(hours=1)  # a passkey service with a stale clock
    assert kept.add("other@example.com") is SharedVerdict.NOT_ALLOWED
    assert kept.remove() is SharedVerdict.NOT_ALLOWED
    assert kept.graph.probed == []
    kept.hello.signed = None
    assert kept.remove() is SharedVerdict.PASSKEY_FAILED


def test_the_same_refresh_token_back_is_not_sealed_again() -> None:
    kept = _List(answer=grant("Mail.Read", "User.Read", "Mail.Read.Shared", refresh=REFRESH))
    assert kept.add() is SharedVerdict.ADDED
    assert kept.sealer.sealed == []


def test_an_owner_lowered_to_admin_before_coming_back_cannot_finish_an_opted_in_sign_in() -> None:
    connect = _Connect(WITH_SHARED)
    assert connect.start(shared=True).verdict is OAuthVerdict.STARTED
    state = str(connect.directories["common"].urls[-1]["state"])
    lowered = Principal(role=Role.ADMIN, user_id=OWNER.user_id)  # the same person, no longer the owner
    outcome = run(connect.control.finish(state, CODE, None, principal=lowered, channel=Channel.DASHBOARD,
                                         now=NOW + timedelta(minutes=2), binding=BINDING))  # fmt: skip
    assert outcome.verdict is OAuthVerdict.NOT_ALLOWED
    assert connect.pool.touching("email_mailboxes") == []
