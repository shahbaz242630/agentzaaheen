"""Connecting an Outlook mailbox with the customer's own Entra app, with no database or network (ADR-045 E2).

The same stand-in pool, sealer and Windows Hello as the Gmail tests
(``test_policy_email_connect``); Microsoft and Graph are stand-ins that note
which directory each call was for. Every id, token and secret is made up at run
time; addresses are example.com; the directory GUID is all zeros and ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import AttemptLimiter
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
    client_problem,
    oauth_purpose,
    says,
)
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk.email import TokenAnswer, TokenGrant
from agentzaaheen.core.store import Database, SlotKey
from tests.fixtures.principals import OWNER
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
from tests.unit.test_policy_email_connect import (
    SPEC as GMAIL_SPEC,
)

GRAPH = "https://graph.microsoft.com/"
MAIL_READ = f"{GRAPH}Mail.Read"
USER_READ = f"{GRAPH}User.Read"
CLIENT_ID = "0000aaaa-11bb-4cc2-8dd3-eeeeee444444"
SECRET = SecretStr("fake~entra." + "s" * 30)
DIRECTORY = "00000000-1111-4111-8111-111111111111"
SPEC = ConnectSpec.model_validate(
    {
        "display_name": "Outlook",
        "applies_to": "any",
        "key_format": "oauth",
        "oauth": {"provider": "microsoft", "reader_scopes": [MAIL_READ, USER_READ, "offline_access"]},
        "guide": {"steps": ["Register an app."], "deep_link": "https://entra.example.com/apps"},
        "cards": ["email"],
        "reread": "5m",
    }
)


@dataclass(frozen=True)
class _Facts:
    address: str
    history_id: str | None = None


class _Graph:
    def __init__(self) -> None:
        self.tokens: list[str] = []

    async def profile(self, token: SecretStr) -> _Facts:
        self.tokens.append(token.get_secret_value())
        return _Facts("support@example.com")

    async def any_message(self, token: SecretStr) -> int:
        return 0  # an empty Inbox still proves the token can list mail


def grant(*scopes: str, refresh: SecretStr | None = REFRESH) -> TokenGrant:
    return TokenGrant(access_token=ACCESS, scopes=frozenset(scopes), refresh_token=refresh)


EXACT = grant("Mail.Read", "User.Read", "profile", "openid", "email", "offline_access")


class _Outlook:
    """An Outlook control over the stand-ins; ``directories`` holds each directory's stand-in Microsoft."""

    def __init__(self, *, answer: TokenAnswer = EXACT, row: dict[str, object] | None = None) -> None:
        self.pool = _Pool(row)
        self.answer = answer
        self.plain = _Google(answer, revokes=False)
        self.directories: dict[str, _Google] = {}
        self.hello = _Hello()
        self.sealer = _Sealer()
        self.states = OAuthStates()
        self.opens: list[SlotKey] = []
        plan = OAuthPlan("outlook", SPEC, self.plain, _Graph(), tenants=self._directory)

        async def opener(slot: SlotKey) -> SecretStr | None:
            self.opens.append(slot)
            return REFRESH

        self.control = OAuthControl(
            Database(self.pool),  # type: ignore[arg-type]  # a stand-in pool: no database needed
            TENANT, WORKSPACE, project="shop", plans=lambda name: plan if name == "outlook" else None,
            states=self.states, limiter=AttemptLimiter(), sealer=self.sealer, passkeys=self.hello,
            opener=opener,
        )  # fmt: skip

    def _directory(self, tenant: str) -> OAuthProvider:
        return self.directories.setdefault(tenant, _Google(self.answer, revokes=False))

    def start(self, **kw: Any) -> OAuthOutcome:
        values: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW,
                                  "redirect_uri": REDIRECT, "binding": BINDING}  # fmt: skip
        client_id = kw.pop("client_id", CLIENT_ID)
        values.update(kw)
        return run(self.control.start("outlook", client_id, SECRET, SIGNED, **values))

    def finish(self, tenant: str = "common") -> OAuthOutcome:
        outcome = self.start(tenant=None if tenant == "common" else tenant)
        assert outcome.verdict is OAuthVerdict.STARTED
        state = str(self.directories[tenant].urls[-1]["state"])
        back = NOW + timedelta(minutes=2)
        common: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": back}
        return run(self.control.finish(state, CODE, None, binding=BINDING, **common))


# ---- the small rules ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("client_id", "fine"),
    [
        (CLIENT_ID, True),
        (CLIENT_ID.upper(), False),  # Entra shows it lowercase; the page lowercases nothing for you
        ("4" * 12 + "-" + "k" * 32 + ".apps.googleusercontent.com", False),
        ("not-a-guid", False),
    ],
)
def test_a_microsoft_client_id_is_the_apps_guid(client_id: str, fine: bool) -> None:
    assert (client_problem(client_id, SECRET, "microsoft") is None) is fine


def test_the_signed_purpose_holds_the_directory_too() -> None:
    common = oauth_purpose(WORKSPACE, "outlook", CLIENT_ID, SECRET, "common")
    assert common != oauth_purpose(WORKSPACE, "outlook", CLIENT_ID, SECRET, DIRECTORY)
    assert common != oauth_purpose(WORKSPACE, "outlook", CLIENT_ID, SECRET)
    assert CLIENT_ID not in common
    assert "common" not in common


def test_microsoft_words_replace_googles_only_where_they_differ() -> None:
    assert says(OAuthVerdict.SCOPES_EXTRA, "microsoft") == MICROSOFT_SAYS[OAuthVerdict.SCOPES_EXTRA]
    assert "Google" not in says(OAuthVerdict.SCOPES_EXTRA, "microsoft")
    assert says(OAuthVerdict.BAD_STATE, "microsoft") == SAYS[OAuthVerdict.BAD_STATE]
    assert says(OAuthVerdict.SCOPES_EXTRA, "google") == SAYS[OAuthVerdict.SCOPES_EXTRA]
    assert says(OAuthVerdict.SCOPES_EXTRA, None) == SAYS[OAuthVerdict.SCOPES_EXTRA]


def test_a_plan_without_directories_always_uses_its_plain_calls() -> None:
    google = _Google(EXACT)
    plan = OAuthPlan("gmail", GMAIL_SPEC, google, _Graph())
    assert plan.provider_for("common") is google
    assert plan.provider_name == "google"
    outlook = _Outlook()
    plan = OAuthPlan("outlook", SPEC, outlook.plain, _Graph(), tenants=outlook._directory)
    assert plan.provider_for(None) is outlook.plain  # no directory saved: the plain ("common") calls
    assert plan.provider_for(DIRECTORY) is outlook.directories[DIRECTORY]


# ---- starting -----------------------------------------------------------------------------------------


def test_starting_with_no_directory_signs_and_uses_common() -> None:
    outlook = _Outlook()
    outcome = outlook.start()
    assert outcome.verdict is OAuthVerdict.STARTED
    assert outcome.says == MICROSOFT_SAYS[OAuthVerdict.STARTED]
    [asked] = outlook.directories["common"].urls
    assert asked["scopes"] == {MAIL_READ, USER_READ, "offline_access"}
    assert outlook.hello.purposes == [oauth_purpose(WORKSPACE, "outlook", CLIENT_ID, SECRET, "common")]
    assert outlook.plain.urls == []


def test_a_typed_directory_is_lowercased_signed_and_used() -> None:
    outlook = _Outlook()
    assert outlook.start(tenant=f"  {DIRECTORY.upper()} ".strip()).verdict is OAuthVerdict.STARTED
    assert list(outlook.directories) == [DIRECTORY]
    assert outlook.hello.purposes == [oauth_purpose(WORKSPACE, "outlook", CLIENT_ID, SECRET, DIRECTORY)]


@pytest.mark.parametrize(
    ("kw", "verdict"),
    [
        ({"tenant": "evil/../common"}, OAuthVerdict.BAD_CLIENT),
        ({"tenant": "login.example.com/x"}, OAuthVerdict.BAD_CLIENT),
        ({"client_id": "4" * 12 + "-" + "k" * 32 + ".apps.googleusercontent.com"}, OAuthVerdict.BAD_CLIENT),
    ],
)
def test_a_wrong_directory_or_client_is_refused_before_anything_is_signed(
    kw: dict[str, Any], verdict: OAuthVerdict
) -> None:
    outlook = _Outlook()
    outcome = outlook.start(**kw)
    assert outcome.verdict is verdict
    assert outcome.says == MICROSOFT_SAYS[verdict]
    assert outlook.hello.purposes == []
    assert outlook.directories == {}
    assert _codes(outlook.pool) == [verdict.value]


def test_options_refuse_a_wrong_directory_and_sign_a_right_one() -> None:
    outlook = _Outlook()
    with pytest.raises(PasskeyError):
        run(outlook.control.start_options("outlook", CLIENT_ID, SECRET, tenant="not a directory"))
    assert run(
        outlook.control.start_options("outlook", CLIENT_ID, SECRET, tenant="Contoso.onmicrosoft.com")
    ) == {"challenge": "x"}
    assert outlook.hello.purposes == [
        oauth_purpose(WORKSPACE, "outlook", CLIENT_ID, SECRET, "contoso.onmicrosoft.com")
    ]


def test_a_directory_sent_with_a_google_client_is_refused_never_ignored() -> None:
    setup = _Setup()
    assert setup.start(tenant="common").verdict is OAuthVerdict.BAD_CLIENT
    assert setup.google.urls == []


# ---- finishing ----------------------------------------------------------------------------------------


def test_microsofts_normalised_grant_is_exact_and_the_directory_is_kept_with_the_client() -> None:
    outlook = _Outlook()
    outcome = outlook.finish(DIRECTORY)
    assert outcome.verdict is OAuthVerdict.DONE
    [exchanged] = outlook.directories[DIRECTORY].exchanged  # swapped at this directory's token endpoint
    assert exchanged["client_id"] == CLIENT_ID
    [upsert] = [a for _, s, a in outlook.pool.touching("workspace_connectors") if "INSERT" in s]
    assert {"client_id": CLIENT_ID, "tenant": DIRECTORY} in upsert
    [start] = [a for _, s, a in outlook.pool.touching("email_mailboxes") if "INSERT" in s]
    assert start[5] is None  # no history id: Graph reads go on from a delta token
    assert [slot.name for slot, *_ in outlook.sealer.sealed] == ["oauth_reader", "oauth_client_secret"]


@pytest.mark.parametrize(
    ("answer", "verdict", "extra", "missing"),
    [
        (grant("Mail.Read", "User.Read", "Mail.ReadWrite"), OAuthVerdict.SCOPES_EXTRA, 1, 0),
        (grant(MAIL_READ, USER_READ, f"{GRAPH}Mail.Send"), OAuthVerdict.SCOPES_EXTRA, 1, 0),
        (grant("Mail.Read", "User.Read", f"{GRAPH}.default"), OAuthVerdict.SCOPES_EXTRA, 1, 0),
        (grant("User.Read", "offline_access"), OAuthVerdict.SCOPES_MISSING, 0, 1),
    ],
)  # fmt: skip
def test_a_wider_or_narrower_microsoft_grant_is_refused_and_nothing_kept(
    answer: TokenGrant, verdict: OAuthVerdict, extra: int, missing: int
) -> None:
    outlook = _Outlook(answer=answer)
    outcome = outlook.finish()
    assert outcome.verdict is verdict
    assert outcome.says == MICROSOFT_SAYS[verdict]
    assert outlook.sealer.sealed == []
    assert outlook.directories["common"].revoked == [REFRESH.get_secret_value()]  # asked; Microsoft says no
    refused = [args for args in outlook.pool.audits() if args[6] == verdict.value]
    assert refused
    details = str(refused[-1])
    assert f"'extra': {extra}" in details
    assert f"'missing': {missing}" in details
    assert "'revoked': False" in details


def test_disconnecting_outlook_deletes_both_tokens_without_opening_them() -> None:
    row = _row("live", connector="outlook")
    row["settings"] = {"client_id": CLIENT_ID, "tenant": DIRECTORY}
    outlook = _Outlook(row=row)
    outcome = run(outlook.control.disconnect("outlook", principal=OWNER, channel=Channel.DASHBOARD, now=NOW))
    assert outcome.verdict is OAuthVerdict.DONE
    assert outlook.opens == []  # Microsoft has no revoke call: the token is not even opened
    deleted = [a for _, s, a in outlook.pool.touching("sealed_secrets") if s.lstrip().startswith("DELETE")]
    assert sorted(str(a[3]) for a in deleted) == [
        "oauth_client_secret",
        "oauth_reader",
        "oauth_sender",
        "oauth_sender_secret",
    ]


def test_an_unknown_connector_refusal_uses_googles_words() -> None:
    outlook = _Outlook()
    outcome = run(outlook.control.disconnect("nothing", principal=OWNER, channel=Channel.DASHBOARD, now=NOW))
    assert outcome.verdict is OAuthVerdict.NOT_CONNECTED
    assert outcome.says == SAYS[OAuthVerdict.NOT_CONNECTED]
