"""Adding a sender beside a mailbox's reader, and taking it away (ADR-SEC-002 rule 1), with no database.

The same stand-in pool, Google, Gmail, sealer and Windows Hello as the reader's tests
(``test_policy_email_connect``), plus a sender row. The sender signs in with its own OAuth app, never the
reader's (amendment c). Every id, token and secret is made up at run time; addresses are example.com.
"""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from typing import Any

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import AttemptLimiter
from agentzaaheen.core.policy.access import Channel
from agentzaaheen.core.policy.email_connect import (
    GOOGLE_APPS,
    MICROSOFT_PERSONAL_APPS,
    MICROSOFT_WORK_APPS,
    NO_REVOKE_CALL,
    NO_TOKEN,
    NOT_REVOKED,
    READER_APP,
    REVOKED,
    SENDER_GONE_SAYS,
    OAuthControl,
    OAuthOutcome,
    OAuthPlan,
    OAuthStates,
    OAuthVerdict,
    sender_purpose,
)
from agentzaaheen.core.sdk.email import TokenAnswer, TokenGrant
from agentzaaheen.core.sdk.email_send import GMAIL_SEND, SENDER_SCOPES
from agentzaaheen.core.store import Database, SlotKey
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.unit.test_policy_email_connect import (
    ACCESS,
    BINDING,
    CLIENT_ID,
    CODE,
    NOW,
    REDIRECT,
    REFRESH,
    SIGNED,
    SPEC,
    TENANT,
    WORKSPACE,
    _Gmail,
    _Google,
    _Hello,
    _Pool,
    _row,
    _Sealer,
    _Setup,
    run,
)
from tests.unit.test_policy_email_outlook import SPEC as OUTLOOK_SPEC
from tests.unit.test_policy_email_outlook import _Graph

USERINFO = "https://www.googleapis.com/auth/userinfo.email"
# The sender's own OAuth app (ADR-SEC-002 amendment c): never the reader's CLIENT_ID. Made-up ids.
SENDER_ID = "5" * 12 + "-" + "s" * 32 + ".apps.google" + "usercontent.com"
SENDER_GUID = "0000bbbb-22cc-4dd3-8ee4-ffffff555555"
SENDER_SECRET = SecretStr("fake-sender-secret-" + "q" * 16)
EXACT = frozenset({GMAIL_SEND, "openid", USERINFO})


def _mailbox() -> dict[str, object]:
    return {
        "connector": "gmail", "address": "support@example.com", "since": NOW, "history_id": "1",
        "last_poll_at": NOW, "last_poll_code": "email.read_ok", "refresh_failures": 0, "sync_cursor": None,
    }  # fmt: skip


def _part(value: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def id_token(email: str = "support@example.com", **claims: object) -> SecretStr:
    body: dict[str, object] = {
        "iss": "https://accounts.google.com", "aud": SENDER_ID,
        "exp": int((NOW + timedelta(hours=1)).timestamp()),
        "email": email, "email_verified": True,
    }  # fmt: skip
    body.update(claims)
    return SecretStr(f"{_part({'alg': 'RS256'})}.{_part(body)}.sig")


def sender_grant(
    scopes: frozenset[str] = EXACT, *, refresh: SecretStr | None = REFRESH, token: SecretStr | None = None
) -> TokenGrant:
    return TokenGrant(access_token=ACCESS, scopes=scopes, refresh_token=refresh, id_token=token or id_token())


class _SenderPool(_Pool):
    """The reader's pool, with a sender row (or none) and a reader that may stop meanwhile."""

    def __init__(self, sender: dict[str, object] | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.sender = sender
        self.sender_moves = True
        self.reader_live_at_store = True

    def answer(self, sql: str) -> object:
        if "SELECT 1 FROM agentzaaheen.workspace_connectors" in sql:
            return 1 if self.reader_live_at_store else None
        if "FROM agentzaaheen.email_senders" in sql and sql.lstrip().startswith("SELECT"):
            return self.sender
        if "UPDATE agentzaaheen.email_senders SET status" in sql:
            return "gmail" if self.sender_moves else None
        return super().answer(sql)


def sender_row(status: str = "live") -> dict[str, object]:
    return {
        "connector": "gmail", "address": "support@example.com", "status": status, "connected_by": OWNER.actor,
        "connected_at": NOW, "changed_by": OWNER.actor, "changed_at": NOW, "last_check_at": NOW,
        "last_check_code": "email.sender_ok", "refresh_failures": 0, "client_id": SENDER_ID, "tenant": None,
    }  # fmt: skip


class _World:
    def __init__(  # each stand-in, named
        self,
        *,
        answer: TokenAnswer | Exception | None = None,
        row: dict[str, object] | None = None,
        mailbox: dict[str, object] | None = None,
        sender: dict[str, object] | None = None,
        secret: SecretStr | None = REFRESH,
        hello: _Hello | None = None,
        vault: bool = True,
        outlook: bool = False,
    ) -> None:
        self.pool = _SenderPool(sender, row=_row("live") if row is None else row,
                                mailbox=_mailbox() if mailbox is None else mailbox)  # fmt: skip
        self.google = _Google(sender_grant() if answer is None else answer)
        self.hello = hello or _Hello()
        self.sealer = _Sealer()
        self.states = OAuthStates()
        self.opens: list[SlotKey] = []
        self.graph = _Graph()
        if outlook:
            plan = OAuthPlan("gmail", OUTLOOK_SPEC, self.google, self.graph, tenants=lambda _t: self.google)
        else:
            plan = OAuthPlan("gmail", SPEC, self.google, _Gmail())
        self.installed = True
        self.client_id = SENDER_GUID if outlook else SENDER_ID

        async def opener(slot: SlotKey) -> SecretStr | None:
            self.opens.append(slot)
            return secret

        self.control = OAuthControl(
            Database(self.pool),  # type: ignore[arg-type]  # a stand-in pool: no database needed
            TENANT, WORKSPACE, project="shop",
            plans=lambda name: plan if name == "gmail" and self.installed else None,
            states=self.states, limiter=AttemptLimiter(), sealer=self.sealer if vault else None,
            passkeys=self.hello, opener=opener,
        )  # fmt: skip

    def start(self, **kw: Any) -> OAuthOutcome:
        values: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW,
                                  "redirect_uri": REDIRECT, "binding": BINDING}  # fmt: skip
        credential = kw.pop("credential", SIGNED)
        client_id = kw.pop("client_id", self.client_id)
        client_secret = kw.pop("client_secret", SENDER_SECRET)
        values.update(kw)
        return run(self.control.start_sender("gmail", client_id, client_secret, credential, **values))

    def options(self, **kw: Any) -> dict[str, object]:
        client_id = kw.pop("client_id", self.client_id)
        return run(
            self.control.sender_options("gmail", client_id, kw.pop("client_secret", SENDER_SECRET), **kw)
        )

    def finish(self, **kw: Any) -> OAuthOutcome:
        started = self.start()
        assert started.verdict is OAuthVerdict.SENDER_STARTED
        state = str(self.google.urls[-1]["state"])
        values: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD,
                                  "now": NOW + timedelta(minutes=2), "binding": BINDING}  # fmt: skip
        values.update(kw)
        return run(self.control.finish(state, CODE, None, **values))

    def audited(self) -> list[str]:
        return [str(args[4]) for args in self.pool.audits()]

    def ran(self, piece: str) -> list[tuple[int, str, tuple[object, ...]]]:
        return [call for call in self.pool.statements() if piece in call[1]]


# ---- starting ---------------------------------------------------------------------------------------------


def test_the_sender_purpose_names_the_project_connector_and_its_own_app_but_no_secret() -> None:
    purpose = sender_purpose(WORKSPACE, "gmail", SENDER_ID, SENDER_SECRET)
    assert purpose.startswith(f"step:conn:{WORKSPACE}:gmail:")
    assert purpose.endswith(":sender")
    assert SENDER_ID not in purpose
    assert SENDER_SECRET.get_secret_value() not in purpose
    assert sender_purpose(WORKSPACE, "gmail", SENDER_ID, SENDER_SECRET, "common") != purpose
    assert sender_purpose(WORKSPACE, "gmail", SENDER_ID, SecretStr("another-fake-secret")) != purpose
    assert sender_purpose(WORKSPACE, "gmail", CLIENT_ID, SENDER_SECRET) != purpose


def test_an_owner_starts_a_sender_sign_in_asking_to_send_only_with_its_own_app() -> None:
    world = _World()
    outcome = world.start()
    assert outcome.verdict is OAuthVerdict.SENDER_STARTED
    assert outcome.url is not None
    asked = world.google.urls[-1]
    assert asked["scopes"] == SENDER_SCOPES["google"]
    assert asked["client_id"] == SENDER_ID  # never the reader's
    assert world.hello.purposes == [sender_purpose(WORKSPACE, "gmail", SENDER_ID, SENDER_SECRET)]
    assert world.opens == []  # the reader's secret is never opened for the sender
    assert "connections.sender_start" in world.audited()


def test_sender_options_sign_exactly_adding_a_sender() -> None:
    world = _World()
    assert world.options() == {"challenge": "x"}
    assert world.hello.purposes == [sender_purpose(WORKSPACE, "gmail", SENDER_ID, SENDER_SECRET)]


@pytest.mark.parametrize("outlook", [False, True])
def test_the_readers_own_app_is_refused_for_sending_in_plain_words(outlook: bool) -> None:
    same = SENDER_GUID if outlook else CLIENT_ID
    row = {**_row("live"), "settings": {"client_id": same, "tenant": "common"}} if outlook else None
    world = _World(outlook=outlook, row=row)
    outcome = world.start(client_id=same)
    assert outcome.verdict is OAuthVerdict.SENDER_SAME_APP
    assert outcome.says == (
        "Use a separate app for sending: one app for reading and sending breaks both. See the set-up guide."
    )
    assert world.hello.purposes == []
    assert world.google.urls == []
    assert "connections.sender_same_app" in [str(args[6]) for args in world.pool.audits()]
    with pytest.raises(PasskeyError) as caught:
        world.options(client_id=same)
    assert caught.value.code == OAuthVerdict.SENDER_SAME_APP.value


@pytest.mark.parametrize(
    "change",
    [
        {"client_id": "not-a-client-id"},
        {"client_secret": SecretStr("short")},
        {"client_secret": SecretStr("has a space in it")},
        {"tenant": "common"},  # Google has no directory: refused, never ignored
    ],
)
def test_a_sender_app_that_does_not_look_right_is_refused_before_anything_is_signed(
    change: dict[str, Any],
) -> None:
    world = _World()
    assert world.start(**change).verdict is OAuthVerdict.BAD_CLIENT
    assert world.hello.purposes == []
    assert world.google.urls == []


def test_an_outlook_sender_uses_the_readers_directory_unless_another_is_typed() -> None:
    row = {**_row("live"), "settings": {"client_id": CLIENT_ID, "tenant": "contoso.example.com"}}
    world = _World(outlook=True, row=row)
    assert world.start().verdict is OAuthVerdict.SENDER_STARTED
    assert world.hello.purposes == [
        sender_purpose(WORKSPACE, "gmail", SENDER_GUID, SENDER_SECRET, "contoso.example.com")
    ]
    typed = _World(outlook=True, row=row)
    assert typed.start(tenant="organizations").verdict is OAuthVerdict.SENDER_STARTED
    assert typed.hello.purposes == [
        sender_purpose(WORKSPACE, "gmail", SENDER_GUID, SENDER_SECRET, "organizations")
    ]
    bad = _World(outlook=True, row=row)
    assert bad.start(tenant="not a directory").verdict is OAuthVerdict.BAD_CLIENT


def test_an_outlook_sender_with_a_reader_from_before_directories_signs_in_at_common() -> None:
    world = _World(outlook=True)  # the reader's settings name no directory
    assert world.start().verdict is OAuthVerdict.SENDER_STARTED
    assert world.hello.purposes == [sender_purpose(WORKSPACE, "gmail", SENDER_GUID, SENDER_SECRET, "common")]


@pytest.mark.parametrize(
    ("world", "code"),
    [
        (lambda: _World(row=_row("failing")), OAuthVerdict.SENDER_NEEDS_READER),
        (lambda: _World(sender=sender_row("live")), OAuthVerdict.SENDER_ALREADY),
        (lambda: _World(vault=False), OAuthVerdict.NO_VAULT),
    ],
)
def test_sender_options_refuse_when_a_sender_cannot_be_added(world: Any, code: OAuthVerdict) -> None:
    made = world()
    with pytest.raises(PasskeyError) as caught:
        made.options()
    assert caught.value.code == code.value
    assert made.hello.purposes == []


@pytest.mark.parametrize(
    ("setup", "verdict"),
    [
        (lambda w: setattr(w, "installed", False), OAuthVerdict.UNKNOWN_CONNECTOR),
        (lambda w: w.pool.__setattr__("row", None), OAuthVerdict.SENDER_NEEDS_READER),
        (lambda w: w.pool.__setattr__("mailbox", None), OAuthVerdict.SENDER_NEEDS_READER),
        (
            lambda w: w.pool.__setattr__("row", {**_row("live"), "settings": {}}),
            OAuthVerdict.SENDER_NEEDS_READER,
        ),
        (lambda w: w.pool.__setattr__("sender", sender_row("live")), OAuthVerdict.SENDER_ALREADY),
    ],
)
def test_a_sender_is_only_added_beside_a_live_reader_and_never_twice(
    setup: Any, verdict: OAuthVerdict
) -> None:
    world = _World()
    setup(world)
    assert world.start().verdict is verdict
    assert world.google.urls == []


def test_a_sender_may_be_added_again_after_it_was_disconnected() -> None:
    assert _World(sender=sender_row("disconnected")).start().verdict is OAuthVerdict.SENDER_STARTED


def test_a_sender_for_a_project_it_is_not_offered_to_is_refused() -> None:
    world = _World()
    only_other = OAuthPlan(
        "gmail", SPEC.model_copy(update={"applies_to": ("other",)}), world.google, _Gmail()
    )
    world.control._plans = lambda name: only_other  # offered to another project only
    assert world.start().verdict is OAuthVerdict.NOT_FOR_PROJECT


def test_a_member_cannot_add_a_sender_and_nothing_is_signed() -> None:
    world = _World()
    assert world.start(principal=MEMBER).verdict is OAuthVerdict.NOT_ALLOWED
    assert world.hello.purposes == []


def test_starting_without_a_signature_asks_for_one() -> None:
    assert _World().start(credential=None).verdict is OAuthVerdict.NEEDS_PASSKEY


def test_a_failed_or_stale_signature_starts_nothing() -> None:
    assert _World(hello=_Hello(signed=None)).start().verdict is OAuthVerdict.PASSKEY_FAILED
    stale = _World(hello=_Hello(signed=NOW - timedelta(hours=1)))
    assert stale.start().verdict is OAuthVerdict.NOT_ALLOWED


def test_a_signature_made_a_moment_after_the_request_began_counts() -> None:
    later = _Hello(signed=NOW + timedelta(seconds=1))  # Windows Hello answers after the page asked
    assert _World(hello=later).start().verdict is OAuthVerdict.SENDER_STARTED
    reader = _Setup(hello=_Hello(signed=NOW + timedelta(seconds=1)))  # the reader's own sign-in (E1) too
    assert reader.start().verdict is OAuthVerdict.STARTED


def test_no_vault_starts_nothing() -> None:
    assert _World(vault=False).start().verdict is OAuthVerdict.NO_VAULT


def test_too_many_tries_or_sign_ins_waiting_start_nothing() -> None:
    world = _World()
    world.control._limiter = AttemptLimiter(limit=0)  # no tries left
    assert world.start().verdict is OAuthVerdict.RATE_LIMITED
    busy = _World()
    busy.control._states = OAuthStates(limit=0)  # nothing may wait
    assert busy.start().verdict is OAuthVerdict.BUSY


# ---- finishing: the sender's proof --------------------------------------------------------------------


def test_an_exact_send_grant_for_the_same_mailbox_is_sealed_as_the_sender_and_audited() -> None:
    world = _World()
    outcome = world.finish()
    assert outcome.verdict is OAuthVerdict.SENDER_DONE
    token, secret = world.sealer.sealed
    assert (token[0].name, token[1], token[3]) == ("oauth_sender", REFRESH.get_secret_value(), "read_write")
    # The sender app's own client secret, in its own slot (ADR-SEC-002 amendment c).
    assert (secret[0].name, secret[1]) == ("oauth_sender_secret", SENDER_SECRET.get_secret_value())
    exchanged = world.google.exchanged[-1]
    assert (exchanged["client_id"], exchanged["secret"]) == (SENDER_ID, SENDER_SECRET.get_secret_value())
    kept = world.ran("INSERT INTO agentzaaheen.email_senders")
    assert kept
    assert kept[0][2][3] == "support@example.com"
    assert kept[0][2][-2:] == (SENDER_ID, None)  # its own client id kept on the row (no directory: Google)
    assert "email.sender_connected" in world.audited()
    numbers = {n for n, sql, _ in world.pool.statements() if "email_senders" in sql and "INSERT" in sql}
    assert numbers == {n for n, _sql, _ in world.ran("INSERT INTO agentzaaheen.sealed_secrets")}


def test_an_admin_may_add_a_sender_too() -> None:
    world = _World()
    started = world.start(principal=ADMIN)
    assert started.verdict is OAuthVerdict.SENDER_STARTED
    state = str(world.google.urls[-1]["state"])
    back = run(world.control.finish(state, CODE, None, principal=ADMIN, channel=Channel.DASHBOARD,
                                    now=NOW + timedelta(minutes=1), binding=BINDING))  # fmt: skip
    assert back.verdict is OAuthVerdict.SENDER_DONE


@pytest.mark.parametrize(
    ("scopes", "verdict"),
    [
        (EXACT | {"https://www.googleapis.com/auth/gmail.readonly"}, OAuthVerdict.SENDER_SCOPES_EXTRA),
        (EXACT | {"https://www.googleapis.com/auth/gmail.modify"}, OAuthVerdict.SENDER_SCOPES_EXTRA),
        (frozenset({"openid", USERINFO}), OAuthVerdict.SENDER_SCOPES_MISSING),
    ],
)
def test_a_sender_holding_a_read_or_modify_scope_or_missing_send_is_refused_and_revoked(
    scopes: frozenset[str], verdict: OAuthVerdict
) -> None:
    world = _World(answer=sender_grant(scopes))
    outcome = world.finish()
    assert outcome.verdict is verdict
    assert world.sealer.sealed == []
    assert world.google.revoked == [REFRESH.get_secret_value()]
    assert "email.scope_refused" in world.audited()


@pytest.mark.parametrize(
    ("token", "verdict"),
    [
        (id_token("someone@example.com"), OAuthVerdict.SENDER_MISMATCH),
        (id_token(email_verified=False), OAuthVerdict.SENDER_NO_ADDRESS),
    ],
)
def test_a_sender_for_another_mailbox_or_an_unproven_one_is_refused(
    token: SecretStr, verdict: OAuthVerdict
) -> None:
    world = _World(answer=sender_grant(token=token))
    assert world.finish().verdict is verdict
    assert world.sealer.sealed == []
    assert world.google.revoked == [REFRESH.get_secret_value()]


def test_a_mismatch_says_email_sender_mismatch() -> None:
    world = _World(answer=sender_grant(token=id_token("someone@example.com")))
    world.finish()
    assert "email.sender_mismatch" in [str(args[6]) for args in world.pool.audits()]


def test_a_sender_grant_with_no_lasting_token_is_refused() -> None:
    world = _World(answer=sender_grant(refresh=None))
    assert world.finish().verdict is OAuthVerdict.NO_REFRESH_TOKEN
    assert world.google.revoked == [ACCESS.get_secret_value()]


def test_a_reader_whose_mailbox_went_meanwhile_keeps_no_sender() -> None:
    world = _World()
    started = world.start()
    assert started.verdict is OAuthVerdict.SENDER_STARTED
    world.pool.mailbox = None
    state = str(world.google.urls[-1]["state"])
    back = run(world.control.finish(state, CODE, None, principal=OWNER, channel=Channel.DASHBOARD,
                                    now=NOW + timedelta(minutes=1), binding=BINDING))  # fmt: skip
    assert back.verdict is OAuthVerdict.SENDER_NEEDS_READER


def test_a_reader_that_stopped_before_the_sender_was_kept_keeps_nothing() -> None:
    world = _World()
    world.pool.reader_live_at_store = False
    assert world.finish().verdict is OAuthVerdict.SENDER_NEEDS_READER
    assert world.google.revoked == [REFRESH.get_secret_value()]
    assert world.ran("INSERT INTO agentzaaheen.email_senders") == []


def test_a_member_cannot_finish_a_senders_sign_in() -> None:
    world = _World()
    world.start()
    state = str(world.google.urls[-1]["state"])
    back = run(world.control.finish(state, CODE, None, principal=MEMBER, channel=Channel.DASHBOARD,
                                    now=NOW + timedelta(minutes=1), binding=BINDING))  # fmt: skip
    assert back.verdict is OAuthVerdict.NOT_ALLOWED


def test_a_google_sign_in_token_made_for_the_readers_app_proves_no_address() -> None:
    world = _World(answer=sender_grant(token=id_token(aud=CLIENT_ID)))
    assert world.finish().verdict is OAuthVerdict.SENDER_NO_ADDRESS
    assert world.sealer.sealed == []


def test_an_outlook_sender_proves_its_address_with_graph() -> None:
    scopes = frozenset({"Mail.Send", "User.Read", "offline_access"})
    graph_exact = TokenGrant(access_token=ACCESS, scopes=scopes, refresh_token=REFRESH)
    row = {**_row("live"), "settings": {"client_id": CLIENT_ID, "tenant": "common"}}
    world = _World(answer=graph_exact, outlook=True, row=row)
    assert world.finish().verdict is OAuthVerdict.SENDER_DONE
    assert world.graph.tokens == [ACCESS.get_secret_value()]
    assert world.google.urls[-1]["scopes"] == SENDER_SCOPES["microsoft"]
    [(_n, _sql, args)] = world.ran("INSERT INTO agentzaaheen.email_senders")
    assert args[-2:] == (SENDER_GUID, "common")  # its own app and directory, for every refresh


def test_an_outlook_sender_whose_address_cannot_be_read_is_refused() -> None:
    graph_exact = TokenGrant(
        access_token=ACCESS, scopes=frozenset({"Mail.Send", "User.Read"}), refresh_token=REFRESH
    )
    world = _World(answer=graph_exact, outlook=True)

    async def broken(token: SecretStr) -> Any:
        raise NetError(NetErrorCode.AUTH, "no")

    world.graph.profile = broken  # type: ignore[method-assign]  # Graph refuses the profile
    assert world.finish().verdict is OAuthVerdict.SENDER_NO_ADDRESS


# ---- disconnecting the sender -------------------------------------------------------------------------


def _disconnect(world: _World) -> OAuthOutcome:
    return run(world.control.disconnect_sender("gmail", principal=ADMIN, channel=Channel.DASHBOARD, now=NOW))


def _audit_details(world: _World, action: str) -> dict[str, object]:
    [args] = [a for a in world.pool.audits() if a[4] == action]
    details = args[10]
    return dict(json.loads(details) if isinstance(details, str) else details)  # type: ignore[arg-type]


def test_disconnecting_a_sender_with_its_own_app_revokes_it_at_google_then_deletes_its_token() -> None:
    world = _World(sender=sender_row("live"))
    outcome = _disconnect(world)
    assert outcome.verdict is OAuthVerdict.DONE
    assert outcome.says == SENDER_GONE_SAYS[REVOKED]
    assert world.hello.purposes == []  # no passkey: it only takes access away
    assert world.google.revoked == [REFRESH.get_secret_value()]  # the sender's own app's grant only
    assert [slot.name for slot in world.opens] == ["oauth_sender"]
    deleted = world.ran("DELETE FROM agentzaaheen.sealed_secrets")
    assert [args[3] for _, _, args in deleted] == ["oauth_sender", "oauth_sender_secret"]
    details = _audit_details(world, "email.sender_disconnected")
    assert details["revoke"] == REVOKED
    assert REFRESH.get_secret_value() not in json.dumps(details)


@pytest.mark.parametrize("refusal", [False, NetError(NetErrorCode.UNAVAILABLE, "down"), RuntimeError("odd")])
def test_a_revoke_google_refuses_or_that_fails_never_stops_the_disconnect(refusal: bool | Exception) -> None:
    world = _World(sender=sender_row("live"))
    world.google.revokes = refusal
    outcome = _disconnect(world)
    assert (outcome.verdict, outcome.says) == (OAuthVerdict.DONE, SENDER_GONE_SAYS[NOT_REVOKED])
    assert GOOGLE_APPS in outcome.says
    deleted = world.ran("DELETE FROM agentzaaheen.sealed_secrets")
    assert [args[3] for _, _, args in deleted] == ["oauth_sender", "oauth_sender_secret"]
    assert _audit_details(world, "email.sender_disconnected")["revoke"] == NOT_REVOKED


def test_a_sender_on_the_readers_app_is_not_revoked_since_that_would_end_reading_too() -> None:
    for client_id in (None, CLIENT_ID.upper()):  # added before amendment c, or the reader's own client id
        world = _World(sender={**sender_row("live"), "client_id": client_id})
        outcome = _disconnect(world)
        assert (outcome.verdict, outcome.says) == (OAuthVerdict.DONE, SENDER_GONE_SAYS[READER_APP])
        assert (world.google.revoked, world.opens) == ([], [])
        assert _audit_details(world, "email.sender_disconnected")["revoke"] == READER_APP


def test_a_sender_whose_token_is_gone_is_disconnected_with_where_to_remove_it() -> None:
    world = _World(sender=sender_row("failing"), secret=None)
    outcome = _disconnect(world)
    assert (outcome.verdict, outcome.says) == (OAuthVerdict.DONE, SENDER_GONE_SAYS[NO_TOKEN])
    assert world.google.revoked == []


def test_an_outlook_sender_is_deleted_and_the_words_say_where_to_remove_the_apps_access() -> None:
    world = _World(sender={**sender_row("live"), "client_id": SENDER_GUID, "tenant": "common"}, outlook=True)
    outcome = _disconnect(world)
    assert (outcome.verdict, outcome.says) == (OAuthVerdict.DONE, SENDER_GONE_SAYS[NO_REVOKE_CALL])
    assert MICROSOFT_WORK_APPS in outcome.says
    assert MICROSOFT_PERSONAL_APPS in outcome.says
    assert (world.google.revoked, world.opens) == ([], [])  # its token is not even opened
    assert _audit_details(world, "email.sender_disconnected")["revoke"] == NO_REVOKE_CALL


def test_disconnecting_the_reader_revokes_its_own_app_sender_too() -> None:
    world = _World(sender=sender_row("live"))
    outcome = run(world.control.disconnect("gmail", principal=ADMIN, channel=Channel.DASHBOARD, now=NOW))
    assert outcome.verdict is OAuthVerdict.DONE
    assert world.google.revoked == [REFRESH.get_secret_value()] * 2  # the reader's grant, then the sender's
    assert [slot.name for slot in world.opens] == ["oauth_reader", "oauth_sender"]
    details = _audit_details(world, "connections.disconnect")
    assert (details["revoked"], details["sender_revoke"]) == (True, REVOKED)


def test_disconnecting_the_reader_with_no_sender_revokes_the_reader_only() -> None:
    world = _World(sender=None)
    run(world.control.remove("gmail", principal=ADMIN, channel=Channel.DASHBOARD, now=NOW))
    assert world.google.revoked == [REFRESH.get_secret_value()]
    assert _audit_details(world, "connections.remove")["sender_revoke"] is None


def test_a_member_cannot_disconnect_a_sender_and_an_unknown_one_is_refused() -> None:
    world = _World(sender=sender_row("live"))
    refused = run(
        world.control.disconnect_sender("gmail", principal=MEMBER, channel=Channel.DASHBOARD, now=NOW)
    )
    assert refused.verdict is OAuthVerdict.NOT_ALLOWED
    world.installed = False
    gone = run(world.control.disconnect_sender("gmail", principal=OWNER, channel=Channel.DASHBOARD, now=NOW))
    assert gone.verdict is OAuthVerdict.SENDER_NOT_CONNECTED
    world.installed = True
    world.pool.sender_moves = False
    none = run(world.control.disconnect_sender("gmail", principal=OWNER, channel=Channel.DASHBOARD, now=NOW))
    assert none.verdict is OAuthVerdict.SENDER_NOT_CONNECTED


# ---- the card ---------------------------------------------------------------------------------------------


def test_the_card_shows_the_senders_status_and_last_check() -> None:
    world = _World(sender=sender_row("failing"))
    found = run(world.control.mail_status([world_row()], NOW - timedelta(days=1)))
    assert (found["gmail"].sender_status, found["gmail"].sender_check_code) == ("failing", "email.sender_ok")


def world_row() -> Any:
    from agentzaaheen.core.store import ConnectionRow  # noqa: PLC0415  # only this test builds one

    fields = _row("live")
    fields["last_probe_codes"] = tuple(fields["last_probe_codes"])  # type: ignore[arg-type]
    return ConnectionRow(**fields)  # type: ignore[arg-type]
