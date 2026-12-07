"""Adding a sender beside a mailbox's reader, and taking it away (ADR-SEC-002 rule 1), with no database.

The same stand-in pool, Google, Gmail, sealer and Windows Hello as the reader's tests
(``test_policy_email_connect``), plus a sender row. Every id, token and secret is made up at run time;
addresses are example.com.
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
        "iss": "https://accounts.google.com", "aud": CLIENT_ID,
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
        "last_check_code": "email.sender_ok", "refresh_failures": 0,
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
        values.update(kw)
        return run(self.control.start_sender("gmail", credential, **values))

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


def test_the_sender_purpose_names_the_project_connector_and_client_but_no_secret() -> None:
    purpose = sender_purpose(WORKSPACE, "gmail", CLIENT_ID)
    assert purpose.startswith(f"step:conn:{WORKSPACE}:gmail:")
    assert purpose.endswith(":sender")
    assert CLIENT_ID not in purpose
    assert sender_purpose(WORKSPACE, "gmail", CLIENT_ID, "common") != purpose


def test_an_owner_starts_a_sender_sign_in_asking_to_send_only_with_the_readers_own_client() -> None:
    world = _World()
    outcome = world.start()
    assert outcome.verdict is OAuthVerdict.SENDER_STARTED
    assert outcome.url is not None
    asked = world.google.urls[-1]
    assert asked["scopes"] == SENDER_SCOPES["google"]
    assert asked["client_id"] == CLIENT_ID
    assert world.hello.purposes == [sender_purpose(WORKSPACE, "gmail", CLIENT_ID)]
    assert [slot.name for slot in world.opens] == ["oauth_client_secret"]  # the reader's secret, opened once
    assert "connections.sender_start" in world.audited()


def test_sender_options_sign_exactly_adding_a_sender() -> None:
    world = _World()
    assert run(world.control.sender_options("gmail")) == {"challenge": "x"}
    assert world.hello.purposes == [sender_purpose(WORKSPACE, "gmail", CLIENT_ID)]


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
        run(made.control.sender_options("gmail"))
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


def test_a_reader_secret_that_will_not_open_starts_nothing() -> None:
    assert _World(secret=None).start().verdict is OAuthVerdict.SENDER_NEEDS_READER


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
    [(slot, secret, _ends, access)] = world.sealer.sealed
    assert (slot.name, secret, access) == ("oauth_sender", REFRESH.get_secret_value(), "read_write")
    kept = world.ran("INSERT INTO agentzaaheen.email_senders")
    assert kept
    assert kept[0][2][3] == "support@example.com"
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


def test_an_outlook_sender_proves_its_address_with_graph() -> None:
    scopes = frozenset({"Mail.Send", "User.Read", "offline_access"})
    graph_exact = TokenGrant(access_token=ACCESS, scopes=scopes, refresh_token=REFRESH)
    row = {**_row("live"), "settings": {"client_id": CLIENT_ID, "tenant": "common"}}
    world = _World(answer=graph_exact, outlook=True, row=row)
    assert world.finish().verdict is OAuthVerdict.SENDER_DONE
    assert world.graph.tokens == [ACCESS.get_secret_value()]
    assert world.google.urls[-1]["scopes"] == SENDER_SCOPES["microsoft"]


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


def test_disconnecting_a_sender_deletes_its_token_at_once_without_a_passkey_or_a_revoke() -> None:
    world = _World(sender=sender_row("live"))
    outcome = run(
        world.control.disconnect_sender("gmail", principal=ADMIN, channel=Channel.DASHBOARD, now=NOW)
    )
    assert outcome.verdict is OAuthVerdict.DONE
    assert world.hello.purposes == []
    assert (
        world.google.revoked == []
    )  # a revoke at Google would end reading too: the token is deleted instead
    deleted = world.ran("DELETE FROM agentzaaheen.sealed_secrets")
    assert [args[3] for _, _, args in deleted] == ["oauth_sender"]
    assert "email.sender_disconnected" in world.audited()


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
