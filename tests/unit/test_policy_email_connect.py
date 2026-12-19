"""Connecting a mailbox with the customer's own OAuth app, without a database or a network (ADR-045 E1).

A stand-in pool records every statement and the connection it ran on, so these
show what reaches the database: both tokens sealed, the connection, the mailbox
row and the audit entry on one connection (one transaction), and nothing stored
when a grant is refused. Google, Gmail, the sealer and Windows Hello are stand-ins.
Every id, token and secret here is made up at run time; addresses are example.com.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import AttemptLimiter, Principal
from agentzaaheen.core.policy.access import Channel
from agentzaaheen.core.policy.email_connect import (
    STATE_TTL,
    MailStatus,
    OAuthControl,
    OAuthOutcome,
    OAuthPlan,
    OAuthStates,
    OAuthVerdict,
    Pending,
    client_problem,
    microsoft_reason,
    oauth_purpose,
    pkce_pair,
    session_binding,
)
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk.email import TokenAnswer, TokenGrant, TokenRefused
from agentzaaheen.core.store import Access, ConnectionRow, Database, SealedRow, SlotKey
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER

TENANT = UUID("00000000-0000-4000-8000-0000000045c1")
WORKSPACE = UUID("00000000-0000-4000-8000-0000000045d1")
OTHER_WORKSPACE = UUID("00000000-0000-4000-8000-0000000045d2")
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
READ = "https://www.googleapis.com/auth/gmail.readonly"
SEND = "https://www.googleapis.com/auth/gmail.send"
CLIENT_ID = "4" * 12 + "-" + "k" * 32 + ".apps.google" + "usercontent.com"
SECRET = SecretStr("fake-client-" + "z" * 20)
CODE = SecretStr("fake-code-" + "c" * 20)
REFRESH = SecretStr("fake-refresh-" + "r" * 20)
ACCESS = SecretStr("fake-access-" + "a" * 20)
SIGNED: dict[str, object] = {"id": "credential-1"}
BINDING = session_binding("session-cookie-1")
REDIRECT = "http://localhost:8765/api/oauth/callback"
SPEC = ConnectSpec.model_validate(
    {
        "display_name": "Gmail",
        "applies_to": "any",
        "key_format": "oauth",
        "oauth": {"provider": "google", "reader_scopes": [READ]},
        "guide": {"steps": ["Make an OAuth app."], "deep_link": "https://console.example.com/credentials"},
        "cards": ["email"],
        "reread": "5m",
    }
)


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


# ---- a stand-in database ----------------------------------------------------------------------------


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


class _Pool:
    """Answers like the database would for one workspace with (or without) one connection and mailbox."""

    def __init__(
        self, row: dict[str, object] | None = None, mailbox: dict[str, object] | None = None
    ) -> None:
        self.calls: list[tuple[int, str, tuple[object, ...]]] = []
        self.row, self.mailbox = row, mailbox
        self.status_moves = True
        self._borrowed = 0

    def acquire(self) -> _Borrowed:
        self._borrowed += 1
        return _Borrowed(_Conn(self, self._borrowed))

    def answer(self, sql: str) -> object:  # noqa: PLR0911  # one answer per kind of statement
        if "FROM agentzaaheen.workspace_connectors WHERE" in sql and sql.lstrip().startswith("SELECT"):
            return self.row
        if "INSERT INTO agentzaaheen.workspace_connectors" in sql:
            return False
        if "UPDATE agentzaaheen.workspace_connectors SET status" in sql:
            return uuid4() if self.status_moves and self.row is not None else None
        if "DELETE FROM agentzaaheen.sealed_secrets" in sql:
            return "oauth_reader"
        if "FROM agentzaaheen.email_mailboxes" in sql:
            return self.mailbox
        if "count(*) FROM agentzaaheen.email_messages" in sql:
            return 3
        if "FROM agentzaaheen.email_classifications" in sql:  # the ladder's counts (E3)
            return [{"class": "L4", "n": 1}, {"class": "L0", "n": 2}]
        return None  # the audit chain's head: empty

    def statements(self) -> list[tuple[int, str, tuple[object, ...]]]:
        return [call for call in self.calls if "set_config" not in call[1]]

    def touching(self, table: str) -> list[tuple[int, str, tuple[object, ...]]]:
        return [call for call in self.statements() if f"agentzaaheen.{table}" in call[1]]

    def audits(self) -> list[tuple[object, ...]]:
        return [args for _, sql, args in self.touching("audit_log") if sql.lstrip().startswith("INSERT")]


def _row(status: str = "live", connector: str = "gmail") -> dict[str, object]:
    then = NOW - timedelta(days=3)
    return {
        "id": uuid4(), "tenant_id": TENANT, "project_id": WORKSPACE, "connector": connector, "status": status,
        "settings": {"client_id": CLIENT_ID}, "connected_by": OWNER.actor, "connected_at": then,
        "rotated_at": None, "status_by": OWNER.actor, "status_at": then, "last_probe_at": then,
        "last_probe_codes": ["oauth.scopes_exact"], "last_read_at": None, "last_read_code": None,
        "created_at": then, "updated_at": then,
    }  # fmt: skip


# ---- stand-in Google, Gmail, sealer and Windows Hello -------------------------------------------------


class _Google:
    def __init__(self, answer: TokenAnswer | Exception, *, revokes: bool | Exception = True) -> None:
        self.answer, self.revokes = answer, revokes
        self.urls: list[dict[str, object]] = []
        self.exchanged: list[dict[str, object]] = []
        self.revoked: list[str] = []

    def authorize_url(
        self, *, client_id: str, redirect_uri: str, scopes: frozenset[str], state: str, challenge: str
    ) -> str:
        self.urls.append({"client_id": client_id, "redirect_uri": redirect_uri, "scopes": scopes,
                          "state": state, "challenge": challenge})  # fmt: skip
        return f"https://accounts.google.com/o/oauth2/v2/auth?state={state}"

    async def exchange(
        self,
        *,
        client_id: str,
        client_secret: SecretStr,
        code: SecretStr,
        verifier: SecretStr,
        redirect_uri: str,
    ) -> TokenAnswer:
        self.exchanged.append({"client_id": client_id, "secret": client_secret.get_secret_value(),
                               "code": code.get_secret_value(), "verifier": verifier.get_secret_value(),
                               "redirect_uri": redirect_uri})  # fmt: skip
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def refresh(
        self, *, client_id: str, client_secret: SecretStr, refresh_token: SecretStr
    ) -> TokenAnswer:
        raise NotImplementedError  # the reader's, not tested here

    async def revoke(self, token: SecretStr) -> bool:
        self.revoked.append(token.get_secret_value())
        if isinstance(self.revokes, Exception):
            raise self.revokes
        return self.revokes


@dataclass(frozen=True)
class _Facts:
    address: str
    history_id: str


class _Gmail:
    def __init__(self, *, fails: Exception | None = None) -> None:
        self.fails = fails
        self.tokens: list[str] = []

    async def profile(self, token: SecretStr) -> _Facts:
        self.tokens.append(token.get_secret_value())
        if self.fails is not None:
            raise self.fails
        return _Facts("support@example.com", "4321")

    async def any_message(self, token: SecretStr) -> int:
        return 1


class _Sealer:
    def __init__(self) -> None:
        self.sealed: list[tuple[SlotKey, str, datetime | None, Access]] = []

    def seal(
        self, slot: SlotKey, secret: SecretStr, *, expires_at: datetime | None, access: Access
    ) -> SealedRow:
        self.sealed.append((slot, secret.get_secret_value(), expires_at, access))
        return SealedRow(slot, 1, "test-key", b"w" * 60, b"c" * 40, expires_at, access)


class _Hello:
    def __init__(self, *, signed: datetime | None = NOW) -> None:
        self.signed = signed
        self.purposes: list[str] = []

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.purposes.append(purpose)
        return {"challenge": "x"}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        self.purposes.append(purpose)
        return self.signed


def grant(scopes: frozenset[str] = frozenset({READ}), refresh: SecretStr | None = REFRESH) -> TokenGrant:
    return TokenGrant(access_token=ACCESS, scopes=scopes, refresh_token=refresh)


class _Setup:
    def __init__(  # each stand-in, named
        self,
        *,
        row: dict[str, object] | None = None,
        mailbox: dict[str, object] | None = None,
        answer: TokenAnswer | Exception | None = None,
        revokes: bool | Exception = True,
        gmail: _Gmail | None = None,
        hello: _Hello | None = None,
        states: OAuthStates | None = None,
        limiter: AttemptLimiter | None = None,
        vault: bool = True,
        project: str = "shop",
        spec: ConnectSpec = SPEC,
        opened: SecretStr | None = REFRESH,
    ) -> None:
        self.pool = _Pool(row, mailbox)
        self.google = _Google(grant() if answer is None else answer, revokes=revokes)
        self.gmail = gmail or _Gmail()
        self.hello = hello or _Hello()
        self.sealer = _Sealer()
        self.states = states or OAuthStates()
        self.installed = True
        self.opens: list[SlotKey] = []
        plan = OAuthPlan("gmail", spec, self.google, self.gmail)

        async def opener(slot: SlotKey) -> SecretStr | None:
            self.opens.append(slot)
            return opened

        self.control = self._control(WORKSPACE, project, plan, limiter, vault, opener)

    def _control(  # each part, named
        self, workspace: UUID, project: str, plan: OAuthPlan, limiter: AttemptLimiter | None, vault: bool,
        opener: Any,
    ) -> OAuthControl:  # fmt: skip
        return OAuthControl(
            Database(self.pool),  # type: ignore[arg-type]  # a stand-in pool: no database needed
            TENANT, workspace, project=project,
            plans=lambda name: plan if name == "gmail" and self.installed else None,
            states=self.states, limiter=limiter or AttemptLimiter(), sealer=self.sealer if vault else None,
            passkeys=self.hello, opener=opener,
        )  # fmt: skip

    def start(self, **kw: Any) -> OAuthOutcome:
        values: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW,
                                  "redirect_uri": REDIRECT, "binding": BINDING}  # fmt: skip
        client_id = kw.pop("client_id", CLIENT_ID)
        secret = kw.pop("secret", SECRET)
        credential = kw.pop("credential", SIGNED)
        values.update(kw)
        return run(self.control.start("gmail", client_id, secret, credential, **values))

    def started(self) -> str:
        outcome = self.start()
        assert outcome.verdict is OAuthVerdict.STARTED
        return str(self.google.urls[-1]["state"])

    def finish(self, state: str, **kw: Any) -> OAuthOutcome:
        back = NOW + timedelta(minutes=2)
        values: dict[str, Any] = {
            "principal": OWNER,
            "channel": Channel.DASHBOARD,
            "now": back,
            "binding": BINDING,
        }
        code = kw.pop("code", CODE)
        error = kw.pop("error", None)
        values.update(kw)
        return run(self.control.finish(state, code, error, **values))


def _codes(pool: _Pool) -> list[str]:
    return [str(args[6]) for args in pool.audits()]  # reason_code


# ---- the small rules ----------------------------------------------------------------------------------


def test_a_pkce_pair_is_a_long_verifier_and_its_s256_challenge() -> None:
    verifier, challenge = pkce_pair()
    raw = verifier.get_secret_value()
    assert 43 <= len(raw) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected
    assert pkce_pair()[1] != challenge


def test_a_session_binding_is_a_hash_never_the_cookie() -> None:
    assert session_binding("abc") == session_binding("abc") != session_binding("abd")
    assert "abc" not in session_binding("abc")
    assert session_binding(None) == session_binding("")


def test_the_signed_purpose_names_this_client_connector_and_project_but_never_the_secret() -> None:
    purpose = oauth_purpose(WORKSPACE, "gmail", CLIENT_ID, SECRET)
    assert purpose.startswith(f"step:conn:{WORKSPACE}:gmail:")
    assert purpose.endswith(":oauth")
    assert SECRET.get_secret_value() not in purpose
    assert CLIENT_ID not in purpose
    assert purpose != oauth_purpose(WORKSPACE, "gmail", CLIENT_ID, SecretStr("fake-other-" + "z" * 20))


@pytest.mark.parametrize(
    ("client_id", "secret", "fine"),
    [
        (CLIENT_ID, SECRET, True),
        ("1234-abc.example.com", SECRET, False),
        (CLIENT_ID, SecretStr("short"), False),
        (CLIENT_ID, SecretStr("has a space in it"), False),
        (CLIENT_ID, SecretStr("café-secret-value"), False),
    ],
)
def test_a_client_is_checked_before_anything_is_signed(client_id: str, secret: SecretStr, fine: bool) -> None:
    assert (client_problem(client_id, secret) is None) is fine


def _pending(workspace: UUID = WORKSPACE) -> Pending:
    return Pending(TENANT, workspace, "gmail", OWNER.actor, BINDING, CLIENT_ID, SECRET, SecretStr("v" * 64))


def test_a_state_is_single_use_and_ends_after_ten_minutes() -> None:
    states = OAuthStates()
    state = states.put(_pending(), NOW)
    assert state is not None
    assert states.workspace_of(state, NOW + timedelta(minutes=9)) == WORKSPACE
    assert states.workspace_of(state, NOW + STATE_TTL) is None
    assert states.take(state, NOW + STATE_TTL) is None  # expired: gone too
    again = states.put(_pending(), NOW)
    assert again is not None
    assert states.take(again, NOW) is not None
    assert states.take(again, NOW) is None  # used up
    assert states.workspace_of("unknown", NOW) is None


def test_too_many_sign_ins_waiting_are_refused_and_old_ones_make_room() -> None:
    states = OAuthStates(limit=1)
    assert states.put(_pending(), NOW) is not None
    assert states.put(_pending(), NOW) is None
    assert states.put(_pending(), NOW + STATE_TTL) is not None  # the first one ended


# ---- starting a sign-in -------------------------------------------------------------------------------


def test_starting_signs_this_client_then_gives_googles_page_with_pkce_and_a_state() -> None:
    setup = _Setup()
    outcome = setup.start()
    assert outcome.verdict is OAuthVerdict.STARTED
    assert outcome.url is not None
    assert outcome.url.startswith("https://accounts.google.com/")
    [asked] = setup.google.urls
    assert asked["client_id"] == CLIENT_ID
    assert asked["redirect_uri"] == REDIRECT
    assert asked["scopes"] == {READ}
    assert setup.hello.purposes == [oauth_purpose(WORKSPACE, "gmail", CLIENT_ID, SECRET)]
    assert setup.states.workspace_of(str(asked["state"]), NOW) == WORKSPACE
    assert _codes(setup.pool) == ["connections.oauth_started"]
    assert setup.pool.touching("sealed_secrets") == []  # nothing stored until the way back
    assert SECRET.get_secret_value() not in repr(setup.pool.calls)


def test_starting_needs_the_passkey_first() -> None:
    setup = _Setup()
    assert setup.start(credential=None).verdict is OAuthVerdict.NEEDS_PASSKEY
    assert setup.google.urls == []
    assert setup.pool.audits() == []


@pytest.mark.parametrize("who", [VIEWER, MEMBER])
def test_only_an_admin_or_the_owner_may_start(who: Principal) -> None:
    setup = _Setup()
    assert setup.start(principal=who).verdict is OAuthVerdict.NOT_ALLOWED
    assert setup.hello.purposes == []


def test_an_admin_may_start() -> None:
    assert _Setup().start(principal=ADMIN).verdict is OAuthVerdict.STARTED


def test_starting_is_rate_limited_with_the_connect_flows_limiter() -> None:
    limiter = AttemptLimiter(limit=1)
    setup = _Setup(limiter=limiter)
    assert setup.start().verdict is OAuthVerdict.STARTED
    assert setup.start().verdict is OAuthVerdict.RATE_LIMITED


@pytest.mark.parametrize(
    ("setup", "kw", "verdict"),
    [
        (lambda: _Setup(project="shop", spec=SPEC.model_copy(update={"applies_to": ("cafe",)})), {},
         OAuthVerdict.NOT_FOR_PROJECT),
        (_Setup, {"client_id": "not-a-client"}, OAuthVerdict.BAD_CLIENT),
        (lambda: _Setup(row=_row("live")), {}, OAuthVerdict.ALREADY_CONNECTED),
        (lambda: _Setup(vault=False), {}, OAuthVerdict.NO_VAULT),
        (lambda: _Setup(hello=_Hello(signed=None)), {}, OAuthVerdict.PASSKEY_FAILED),
        (lambda: _Setup(hello=_Hello(signed=NOW - timedelta(hours=1))), {}, OAuthVerdict.NOT_ALLOWED),
        (lambda: _Setup(states=OAuthStates(limit=0)), {}, OAuthVerdict.BUSY),
    ],
)  # fmt: skip
def test_a_start_that_cannot_go_ahead_is_refused_and_audited(
    setup: Any, kw: dict[str, Any], verdict: OAuthVerdict
) -> None:
    made: _Setup = setup()
    assert made.start(**kw).verdict is verdict
    assert made.google.urls == []
    assert _codes(made.pool) == [verdict.value]


def test_an_unknown_connector_is_refused() -> None:
    setup = _Setup()
    setup.installed = False
    assert setup.start().verdict is OAuthVerdict.UNKNOWN_CONNECTOR


def test_a_mailbox_that_needs_reconnecting_may_be_connected_again() -> None:
    assert _Setup(row=_row("failing")).start().verdict is OAuthVerdict.STARTED


def test_the_passkey_options_sign_exactly_this_client() -> None:
    setup = _Setup()
    assert run(setup.control.start_options("gmail", CLIENT_ID, SECRET)) == {"challenge": "x"}
    assert setup.hello.purposes == [oauth_purpose(WORKSPACE, "gmail", CLIENT_ID, SECRET)]


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (_Setup, "connections.oauth_bad_client"),
        (lambda: _Setup(vault=False), "connections.no_vault"),
    ],
)
def test_options_are_refused_with_a_code(setup: Any, code: str) -> None:
    made: _Setup = setup()
    client_id = "nope" if code.endswith("bad_client") else CLIENT_ID
    with pytest.raises(PasskeyError) as caught:
        run(made.control.start_options("gmail", client_id, SECRET))
    assert caught.value.code == code


# ---- finishing: the proof -----------------------------------------------------------------------------


def test_a_proven_grant_seals_both_secrets_and_connects_in_one_transaction() -> None:
    setup = _Setup()
    state = setup.started()
    outcome = setup.finish(state)
    assert outcome.verdict is OAuthVerdict.DONE
    [exchanged] = setup.google.exchanged
    assert (exchanged["code"], exchanged["secret"], exchanged["redirect_uri"]) == (
        CODE.get_secret_value(), SECRET.get_secret_value(), REDIRECT,
    )  # fmt: skip
    assert setup.gmail.tokens == [ACCESS.get_secret_value()]  # the probe used the access token only
    names = [(slot.name, secret) for slot, secret, _, _ in setup.sealer.sealed]
    assert names == [
        ("oauth_reader", REFRESH.get_secret_value()),
        ("oauth_client_secret", SECRET.get_secret_value()),
    ]
    assert all(slot.connector == "gmail" and slot.project_id == WORKSPACE for slot, *_ in setup.sealer.sealed)
    back = NOW + timedelta(minutes=2)  # when the sign-in came back
    assert all(ends == back + timedelta(days=365) for _, _, ends, _ in setup.sealer.sealed)
    stored = setup.pool.touching("sealed_secrets") + setup.pool.touching("workspace_connectors")
    stored += setup.pool.touching("email_mailboxes")
    writes = {number for number, sql, _ in stored if not sql.lstrip().startswith("SELECT")}
    assert len(writes) == 1  # one connection: one transaction
    [mailbox] = setup.pool.touching("email_mailboxes")
    # Nothing older than the connect is read; no shared mailboxes were asked for (ADR-SEC-020).
    assert mailbox[2][3:] == ("support@example.com", back, "4321", False)
    [upsert] = [args for _, sql, args in setup.pool.touching("workspace_connectors") if "INSERT" in sql]
    assert upsert[4] == {"client_id": CLIENT_ID}  # the settings: the client id only, never the secret
    assert upsert[8] == ["oauth.scopes_exact", "probe.read.passed", "probe.read.http_200"]
    assert _codes(setup.pool)[-1] == "connections.done"
    assert setup.google.revoked == []


def test_a_wider_grant_is_refused_revoked_and_nothing_is_stored() -> None:
    setup = _Setup(answer=grant(frozenset({READ, SEND})))
    outcome = setup.finish(setup.started())
    assert outcome.verdict is OAuthVerdict.SCOPES_EXTRA
    assert setup.google.revoked == [REFRESH.get_secret_value()]
    assert setup.sealer.sealed == []
    assert setup.pool.touching("sealed_secrets") == []
    assert setup.gmail.tokens == []  # not even read with it
    assert _codes(setup.pool)[-1] == "connections.oauth_scopes_extra"


def test_a_narrower_grant_is_refused_and_its_access_token_revoked_when_there_is_no_refresh() -> None:
    setup = _Setup(answer=grant(frozenset(), refresh=None), revokes=NetError(NetErrorCode.TIMEOUT, "slow"))
    assert setup.finish(setup.started()).verdict is OAuthVerdict.SCOPES_MISSING
    assert setup.google.revoked == [ACCESS.get_secret_value()]  # tried; its failure is only logged


def test_a_grant_with_no_lasting_token_is_refused() -> None:
    setup = _Setup(answer=grant(refresh=None))
    assert setup.finish(setup.started()).verdict is OAuthVerdict.NO_REFRESH_TOKEN
    assert setup.google.revoked == [ACCESS.get_secret_value()]


def test_a_mailbox_that_cannot_be_read_is_refused_and_revoked() -> None:
    setup = _Setup(gmail=_Gmail(fails=NetError(NetErrorCode.AUTH, "refused", status=403)))
    assert setup.finish(setup.started()).verdict is OAuthVerdict.READ_FAILED
    assert setup.google.revoked == [REFRESH.get_secret_value()]
    assert setup.sealer.sealed == []


@pytest.mark.parametrize(
    "answer", [TokenRefused(400, "invalid_grant"), NetError(NetErrorCode.UNAVAILABLE, "down")]
)
def test_a_code_google_will_not_swap_is_refused(answer: TokenAnswer | Exception) -> None:
    setup = _Setup(answer=answer)
    assert setup.finish(setup.started()).verdict is OAuthVerdict.TOKEN_REFUSED
    assert setup.sealer.sealed == []


def test_a_cancelled_sign_in_is_declined_without_asking_google() -> None:
    setup = _Setup()
    assert setup.finish(setup.started(), code=None, error="access_denied").verdict is OAuthVerdict.DECLINED
    assert setup.google.exchanged == []


def test_a_refused_sign_in_keeps_and_explains_microsofts_reason() -> None:
    setup = _Setup()
    outcome = setup.finish(setup.started(), code=None, error="unauthorized_client", reason="AADSTS9002331")
    assert outcome.verdict is OAuthVerdict.DECLINED
    assert "personal Microsoft accounts only" in outcome.says
    audited = [str(args) for args in setup.pool.audits()]
    assert any("unauthorized_client:AADSTS9002331" in args for args in audited)
    assert setup.google.exchanged == []


def test_a_reason_that_is_not_an_aadsts_number_is_dropped() -> None:
    setup = _Setup()
    outcome = setup.finish(setup.started(), code=None, error="access_denied", reason="<b>hi</b>")
    assert outcome.verdict is OAuthVerdict.DECLINED
    assert "<b>" not in outcome.says
    assert not any("<b>" in str(args) for args in setup.pool.audits())


def test_microsofts_reasons_in_plain_words() -> None:
    assert microsoft_reason(None) is None
    assert microsoft_reason("not-a-code") is None
    assert "Directory (tenant) ID" in (microsoft_reason("AADSTS50194") or "")
    assert microsoft_reason("AADSTS1234567") == (
        "Microsoft's own reason code is AADSTS1234567 (look it up on Microsoft Learn)."
    )


def test_a_state_works_once() -> None:
    setup = _Setup()
    state = setup.started()
    assert setup.finish(state).verdict is OAuthVerdict.DONE
    assert setup.finish(state).verdict is OAuthVerdict.BAD_STATE


@pytest.mark.parametrize(
    "kw",
    [
        {"binding": session_binding("another-browser")},
        {"principal": ADMIN},  # someone else than who signed
        {"now": NOW + timedelta(minutes=11)},  # too late
    ],
)
def test_a_sign_in_coming_back_to_the_wrong_browser_person_or_time_is_refused(kw: dict[str, Any]) -> None:
    setup = _Setup()
    assert setup.finish(setup.started(), **kw).verdict is OAuthVerdict.BAD_STATE
    assert setup.google.exchanged == []


def test_a_sign_in_for_another_project_is_refused_here() -> None:
    setup = _Setup()
    state = setup.started()
    plan = OAuthPlan("gmail", SPEC, setup.google, setup.gmail)

    async def opener(_: SlotKey) -> SecretStr | None:
        return None

    other = setup._control(OTHER_WORKSPACE, "cafe", plan, None, True, opener)
    outcome = run(other.finish(state, CODE, None, principal=OWNER, channel=Channel.DASHBOARD, now=NOW,
                               binding=BINDING))  # fmt: skip
    assert outcome.verdict is OAuthVerdict.BAD_STATE


def test_a_viewer_cannot_finish() -> None:
    setup = _Setup()
    assert setup.finish(setup.started(), principal=VIEWER).verdict is OAuthVerdict.NOT_ALLOWED


def test_a_passkey_older_than_fifteen_minutes_cannot_finish() -> None:
    setup = _Setup(states=OAuthStates(ttl=timedelta(hours=1)))
    state = setup.started()
    assert setup.finish(state, now=NOW + timedelta(minutes=20)).verdict is OAuthVerdict.NOT_ALLOWED


def test_a_connector_removed_meanwhile_cannot_finish() -> None:
    setup = _Setup()
    state = setup.started()
    setup.installed = False
    assert setup.finish(state).verdict is OAuthVerdict.UNKNOWN_CONNECTOR


# ---- disconnect and remove ----------------------------------------------------------------------------


def _take(setup: _Setup, how: str = "disconnect", who: Principal = OWNER) -> OAuthOutcome:
    take = setup.control.disconnect if how == "disconnect" else setup.control.remove
    return run(take("gmail", principal=who, channel=Channel.DASHBOARD, now=NOW))


@pytest.mark.parametrize("how", ["disconnect", "remove"])
def test_taking_a_mailbox_away_revokes_it_and_deletes_both_slots(how: str) -> None:
    setup = _Setup(row=_row("live"))
    assert _take(setup, how).verdict is OAuthVerdict.DONE
    assert setup.google.revoked == [REFRESH.get_secret_value()]
    deleted = [args[3] for _, sql, args in setup.pool.touching("sealed_secrets") if "DELETE" in sql]
    assert deleted == [
        "oauth_reader",
        "oauth_client_secret",
        "oauth_sender",
        "oauth_sender_secret",
    ]  # its sender too
    stopped = [args for _, sql, args in setup.pool.touching("email_senders") if "UPDATE" in sql]
    assert [args[3] for args in stopped] == ["disconnected"]
    assert _codes(setup.pool) == ["connections.done"]


def test_a_mailbox_already_stopped_is_taken_away_without_opening_its_token() -> None:
    setup = _Setup(row=_row("disconnected"))
    assert _take(setup, "remove").verdict is OAuthVerdict.DONE
    assert setup.opens == []
    assert setup.google.revoked == []


def test_a_revoke_that_fails_still_takes_the_mailbox_away() -> None:
    setup = _Setup(row=_row("live"), revokes=NetError(NetErrorCode.TIMEOUT, "slow"))
    assert _take(setup).verdict is OAuthVerdict.DONE


def test_a_missing_token_is_not_revoked() -> None:
    setup = _Setup(row=_row("live"), opened=None)
    assert _take(setup).verdict is OAuthVerdict.DONE
    assert setup.google.revoked == []


@pytest.mark.parametrize(
    ("make", "who", "verdict"),
    [
        (lambda: _Setup(row=_row("live")), MEMBER, OAuthVerdict.NOT_ALLOWED),
        (lambda: _Setup(row=None), OWNER, OAuthVerdict.NOT_CONNECTED),
    ],
)
def test_taking_away_is_refused_when_it_may_not_or_cannot(
    make: Any, who: Principal, verdict: OAuthVerdict
) -> None:
    setup: _Setup = make()
    assert _take(setup, who=who).verdict is verdict
    assert setup.google.revoked == []


def test_taking_away_an_uninstalled_or_unmovable_one_says_not_connected() -> None:
    setup = _Setup(row=_row("live"))
    setup.installed = False
    assert _take(setup).verdict is OAuthVerdict.NOT_CONNECTED
    stuck = _Setup(row=_row("live"))
    stuck.pool.status_moves = False
    assert _take(stuck).verdict is OAuthVerdict.NOT_CONNECTED


# ---- the card -----------------------------------------------------------------------------------------


def _connection(status: str = "live", connector: str = "gmail") -> ConnectionRow:
    fields = _row(status, connector)
    fields["last_probe_codes"] = tuple(fields["last_probe_codes"])  # type: ignore[arg-type]
    return ConnectionRow(**fields)  # type: ignore[arg-type]


def test_the_card_counts_emails_and_shows_the_mailbox_never_its_words() -> None:
    mailbox = {"connector": "gmail", "address": "support@example.com", "since": NOW, "history_id": "1",
               "last_poll_at": NOW, "last_poll_code": "email.read_ok", "refresh_failures": 0}  # fmt: skip
    setup = _Setup(mailbox=mailbox)
    rows = [_connection(), _connection(connector="stripe"), _connection("removed")]
    status = run(setup.control.mail_status(rows, NOW))
    classes = {"L0": 2, "L1": 0, "L2": 0, "L3": 0, "L4": 1}  # counts by class only (E3)
    assert status == {"gmail": MailStatus("gmail", "support@example.com", 3, NOW, "email.read_ok", classes)}
    assert setup.control.workspace_id == WORKSPACE


def test_a_connection_without_its_mailbox_row_shows_no_address() -> None:
    status = run(_Setup().control.mail_status([_connection()], NOW))
    assert status["gmail"].address is None
    assert status["gmail"].last_poll_at is None
