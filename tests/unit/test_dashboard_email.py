"""Mailboxes connected from the dashboard, wired into it (ADR-045 E1): plans, the desk, the reader, the vault.

No network and no real database: the stand-in pool of ``test_policy_email_connect``
answers, and Google is never called (nothing here signs in or reads mail).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.summary import InboxFact
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import FixedNames, KnownNames
from agentzaaheen.core.net.gmail import GmailClient, GmailSender
from agentzaaheen.core.net.microsoft import MicrosoftOAuth
from agentzaaheen.core.net.outlook import OutlookClient, OutlookSender
from agentzaaheen.core.policy import AttemptLimiter
from agentzaaheen.core.policy.access import Channel
from agentzaaheen.core.policy.email_connect import OAuthVerdict
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.runner.email_triage import ModelFailure
from agentzaaheen.core.store import Database, SlotKey, StoreError, StoreErrorCode, WorkspaceRow
from agentzaaheen.core.vault import CredentialSlot, Keyring, MasterKey, seal
from tests.fixtures.principals import OWNER
from tests.unit.test_policy_email_connect import CLIENT_ID, NOW, SECRET, TENANT, _Hello, _Pool
from tests.unit.test_policy_email_connect import WORKSPACE as POLICY_WORKSPACE
from tests.unit.test_policy_email_connect import _row as connection_dict
from tools.dashboard_connections import connect_plans
from tools.dashboard_email import EmailWiring, _Later, oauth_specs, provider_plans, send_plans

ROOT = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"
REGISTRY = load_registry(ROOT)
RING = Keyring([MasterKey.generate("email-wiring")], "email-wiring")
WORKSPACE = WorkspaceRow(uuid4(), "shop", "Shop")
SLOT = SlotKey(TENANT, WORKSPACE.workspace_id, "gmail", "oauth_reader", "production")


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


class _VaultPool(_Pool):
    """The stand-in pool, holding one sealed refresh token (or none)."""

    def __init__(self, sealed: dict[str, object] | None = None) -> None:
        super().__init__()
        self.sealed = sealed

    def answer(self, sql: str) -> object:
        if "FROM agentzaaheen.sealed_secrets" in sql and sql.lstrip().startswith("SELECT"):
            return self.sealed
        return super().answer(sql)


def sealed_row(ring: Keyring = RING) -> dict[str, object]:
    slot = CredentialSlot(tenant_id=SLOT.tenant_id, project_id=SLOT.project_id, connector=SLOT.connector,
                          name=SLOT.name, environment=SLOT.environment)  # fmt: skip
    box = seal(SecretStr("fake-refresh-" + "r" * 20), slot, ring)
    return {
        **SLOT.__dict__,
        "format_version": 1,
        "master_key_id": box.master_key_id,
        "wrapped_dek": box.wrapped_dek,
        "ciphertext": box.ciphertext,
        "expires_at": None,
        "access": "read_only",
    }


def wiring(pool: _Pool | None = None, *, keyring: Keyring | None = RING, sleep: Any = None) -> EmailWiring:
    db = Database(pool or _VaultPool())  # type: ignore[arg-type]  # a stand-in pool: no database needed

    async def database() -> Database:
        return db

    timing = {} if sleep is None else {"sleep": sleep}
    return EmailWiring(oauth_specs(REGISTRY, ROOT), database, _Hello(), TENANT, keyring=keyring,
                       clock=lambda: NOW, **timing)  # fmt: skip


# ---- the plans --------------------------------------------------------------------------------------


def test_gmail_is_a_sign_in_plan_and_never_a_key_plan() -> None:
    assert set(oauth_specs(REGISTRY, ROOT)) == {"gmail", "outlook"}
    assert "gmail" not in connect_plans(REGISTRY, ROOT).plans
    made = wiring()
    assert bool(made)
    assert set(made.plans) == set(made.readers) == {"gmail", "outlook"}
    assert made.readers["gmail"].scopes == {"https://www.googleapis.com/auth/gmail.readonly"}


def test_outlook_is_wired_to_microsofts_calls_for_the_customers_own_directory() -> None:
    made = wiring()
    plan, reader = made.plans["outlook"], made.readers["outlook"]
    assert plan.provider_name == reader.kind == "microsoft"
    assert isinstance(plan.provider, MicrosoftOAuth)
    assert plan.provider.tenant == "common"
    assert isinstance(reader.reads, OutlookClient)
    directory = plan.provider_for("00000000-1111-4111-8111-111111111111")
    assert isinstance(directory, MicrosoftOAuth)
    assert directory.tenant == "00000000-1111-4111-8111-111111111111"
    assert isinstance(reader.provider_for("contoso.onmicrosoft.com"), MicrosoftOAuth)
    assert made.readers["gmail"].kind == "google"
    assert made.readers["gmail"].tenants is None
    with pytest.raises(ValueError, match="directory"):  # a bad saved directory is never put in an address
        plan.provider_for("evil.example.com/x")
    control = made.desk().control(WORKSPACE, AttemptLimiter())
    client_id = "0000aaaa-11bb-4cc2-8dd3-eeeeee444444"
    assert run(control.start_options("outlook", client_id, SECRET, tenant="common")) == {"challenge": "x"}


def test_a_connector_with_a_pasted_key_gets_no_sign_in_plan() -> None:
    keyed = connect_plans(REGISTRY, ROOT).plans["stripe"].spec
    plans, readers = provider_plans({"stripe": keyed})
    assert (plans, readers) == ({}, {})


def test_a_switched_off_or_broken_sign_in_connector_is_left_out(tmp_path: Path) -> None:
    assert oauth_specs(REGISTRY, ROOT, off=frozenset({"gmail", "outlook"})) == {}
    broken = tmp_path / "connectors" / "gmail"
    broken.mkdir(parents=True)
    (broken / "plugin.yaml").write_text("id: gmail\n", encoding="utf-8")
    assert oauth_specs(REGISTRY, tmp_path) == {}


def test_with_no_sign_in_connector_there_is_nothing_to_start() -> None:
    empty = EmailWiring({}, _never, _Hello(), TENANT, keyring=RING, clock=lambda: NOW)
    assert not empty
    run(empty.start())  # nothing happens


async def _never() -> Database:  # pragma: no cover - must not be called
    raise AssertionError("the database was opened")


# ---- the desk -----------------------------------------------------------------------------------------


def test_the_desk_offers_gmail_and_its_controls_open_the_database_on_first_use() -> None:
    made = wiring()
    desk = made.desk()
    assert set(desk.catalogue) == {"gmail", "outlook"}
    control = desk.control(WORKSPACE, AttemptLimiter())
    assert control.workspace_id == WORKSPACE.workspace_id
    assert run(control.mail_status([], NOW)) == {}
    assert run(control.start_options("gmail", CLIENT_ID, SECRET)) == {"challenge": "x"}
    common: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}
    started = run(control.start("gmail", CLIENT_ID, SECRET, None, redirect_uri="http://localhost/cb",
                                binding="b", **common))  # fmt: skip
    assert started.verdict is OAuthVerdict.NEEDS_PASSKEY
    assert run(control.finish("u" * 43, None, None, binding="b", **common)).verdict is OAuthVerdict.BAD_STATE
    assert run(control.disconnect("gmail", **common)).verdict is OAuthVerdict.NOT_CONNECTED
    assert run(control.remove("gmail", **common)).verdict is OAuthVerdict.NOT_CONNECTED


# ---- the vault ----------------------------------------------------------------------------------------


def test_a_token_is_opened_from_the_vault_for_one_use() -> None:
    opened = run(wiring(_VaultPool(sealed_row())).open_secret(SLOT))
    assert opened is not None
    assert opened.get_secret_value().startswith("fake-refresh-")


@pytest.mark.parametrize(
    "made",
    [
        lambda: wiring(_VaultPool(None)),  # nothing saved
        lambda: wiring(
            _VaultPool(sealed_row(Keyring([MasterKey.generate("other")], "other")))
        ),  # will not open
        lambda: wiring(keyring=None),  # no master key
    ],
)
def test_a_token_that_is_missing_or_will_not_open_is_none(made: Any) -> None:
    assert run(made().open_secret(SLOT)) is None


# ---- the reader -----------------------------------------------------------------------------------------


def test_the_reader_starts_with_the_app_and_stops_with_it(capsys: pytest.CaptureFixture[str]) -> None:
    async def body() -> None:
        made = wiring()
        await made.start()
        await asyncio.sleep(0)
        await made.close()
        await made.close()  # twice is fine

    run(body())
    assert "read every five minutes" in capsys.readouterr().out


def test_the_reader_does_not_start_without_the_vaults_master_key(capsys: pytest.CaptureFixture[str]) -> None:
    made = wiring(keyring=None)
    run(made.start())
    assert "no vault master key" in capsys.readouterr().out
    assert made._task is None


class _Waits:
    """A stand-in sleep: it writes each wait down and lets the other tasks run."""

    def __init__(self) -> None:
        self.seconds: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)
        await asyncio.sleep(0)


class _LivePool(_VaultPool):
    """The stand-in pool with one workspace, whose Outlook mailbox is connected only when ``live`` is set."""

    def __init__(self) -> None:
        super().__init__(None)
        self.live = False

    def answer(self, sql: str) -> object:
        if "SELECT workspace_id, slug, name FROM agentzaaheen.workspaces" in sql:
            return [{"workspace_id": POLICY_WORKSPACE, "slug": "shop", "name": "Shop"}]
        if "FROM agentzaaheen.workspace_connectors" in sql and "status = 'live'" in sql:
            return [connection_dict("live", "outlook")] if self.live else []
        return super().answer(sql)

    def tokens_opened(self) -> int:
        return len([c for c in self.touching("sealed_secrets") if c[1].lstrip().startswith("SELECT")])


async def _turns(n: int = 20) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


def test_a_database_not_ready_at_start_is_tried_again_and_then_the_reader_reads(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """8 Dec 2026: the database was still starting; the reader gave up for good. Now it keeps trying."""
    pool, waits, tries = _LivePool(), _Waits(), [0]
    pool.live = True
    db = Database(pool)  # type: ignore[arg-type]  # a stand-in pool

    async def database() -> Database:
        tries[0] += 1
        if tries[0] <= 3:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "starting")
        return db

    made = EmailWiring(oauth_specs(REGISTRY, ROOT), database, _Hello(), TENANT, keyring=RING,
                       clock=lambda: NOW, sleep=waits)  # fmt: skip

    async def body() -> None:
        await made.start()
        await _turns()
        await made.close()

    run(body())
    assert waits.seconds[:3] == [10.0, 30.0, 60.0]  # then the reader's own five minutes
    assert pool.tokens_opened() > 0  # the connected mailbox was read
    printed = capsys.readouterr()
    assert "read every five minutes" in printed.out
    events = [json.loads(line)["event"] for line in printed.err.splitlines() if line.startswith("{")]
    assert events.count("dashboard_job_waiting") == 1
    assert events.count("dashboard_job_started") == 1


def test_a_mailbox_connected_after_the_reader_started_is_read() -> None:
    pool, waits = _LivePool(), _Waits()
    made = wiring(pool, sleep=waits)

    async def body() -> tuple[int, int]:
        await made.start()
        await _turns()
        before = pool.tokens_opened()
        pool.live = True  # connected on the Customize page while the dashboard runs
        await _turns()
        after = pool.tokens_opened()
        await made.close()
        return before, after

    before, after = run(body())
    assert before == 0
    assert after > 0


# ---- triage (ADR-045 E3) ----------------------------------------------------------------------------------


class _Classifier:
    label = "local-gemma"

    async def classify(self, ref: object, subject: str, body: str | None) -> ModelFailure:  # pragma: no cover
        return ModelFailure("error", "net.unavailable")


def test_the_reader_says_how_new_emails_are_sorted(capsys: pytest.CaptureFixture[str]) -> None:
    async def body(made: EmailWiring) -> None:
        await made.start()
        await made.close()

    run(body(wiring()))
    assert "sorted by code rules only" in capsys.readouterr().out
    db = Database(_VaultPool())  # type: ignore[arg-type]

    async def database() -> Database:
        return db

    with_model = EmailWiring(oauth_specs(REGISTRY, ROOT), database, _Hello(), TENANT, keyring=RING,
                             clock=lambda: NOW, classifier=_Classifier())  # fmt: skip
    run(body(with_model))
    out = capsys.readouterr().out
    assert "by the chat's model host while it may have customer data" in out
    assert "local-gemma" not in out  # fixed wording only


def test_a_severe_alert_goes_to_the_phone_through_ntfy() -> None:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    async def database() -> Database:  # pragma: no cover  # an alert opens no database
        raise AssertionError("no database")

    topic = SecretStr("t" * 20)
    made = EmailWiring({}, database, _Hello(), TENANT, keyring=RING, clock=lambda: NOW, topic=topic,
                       transport=httpx.MockTransport(answer))  # fmt: skip
    run(made.alert("Severe email waiting", "Severe email waiting in Shop: money"))
    [request] = sent
    assert request.url.host == "ntfy.sh"
    assert request.content == b"Severe email waiting in Shop: money"
    assert request.headers["Priority"] == "high"


class _CountsPool(_VaultPool):
    def answer(self, sql: str) -> object:
        if "FROM agentzaaheen.email_classifications" in sql:
            return [{"class": "L4", "n": 1}, {"class": "L2", "n": 4}]
        if "FROM agentzaaheen.actions" in sql:  # reply drafts waiting (ADR-045 E4)
            return 3
        return super().answer(sql)


def test_the_briefing_reads_a_workspaces_emails_by_class() -> None:
    counted = run(wiring(_CountsPool()).inbox_fact(WORKSPACE, NOW))
    assert counted == InboxFact(severe=1, high=0, other=4, drafts=3)
    assert run(wiring().inbox_fact(WORKSPACE, NOW)) == InboxFact(severe=1, high=0, other=2)


# ---- approve and send (ADR-SEC-002) -------------------------------------------------------------------


class _ListPool(_VaultPool):
    """The stand-in pool, with empty lists of senders and sends (as the database answers them)."""

    def answer(self, sql: str) -> object:
        if "ORDER BY connector" in sql or "ORDER BY approved_at DESC" in sql:
            return []
        return super().answer(sql)


def test_each_mailbox_gets_its_providers_send_and_thread_check() -> None:
    made = wiring()
    gmail, outlook = made.send_plans["gmail"], made.send_plans["outlook"]
    assert (gmail.kind, outlook.kind) == ("google", "microsoft")
    assert isinstance(gmail.sender, GmailSender)
    assert isinstance(gmail.reads, GmailClient)
    assert isinstance(outlook.sender, OutlookSender)
    assert isinstance(outlook.reads, OutlookClient)
    assert gmail.reader_scopes == {"https://www.googleapis.com/auth/gmail.readonly"}
    assert gmail.tenants is None
    directory = outlook.provider_for("00000000-1111-4111-8111-111111111111")
    assert isinstance(directory, MicrosoftOAuth)
    keyed = connect_plans(REGISTRY, ROOT).plans["stripe"].spec
    assert send_plans({"stripe": keyed}) == {}


def test_the_sender_is_made_once_with_the_name_list_and_the_drafts_page_reaches_it() -> None:
    asked: list[int] = []

    async def names() -> FixedNames:
        asked.append(1)
        return FixedNames(KnownNames.empty())

    db = Database(_ListPool())  # type: ignore[arg-type]  # a stand-in pool: no database needed

    async def database() -> Database:
        return db

    made = EmailWiring(oauth_specs(REGISTRY, ROOT), database, _Hello(), TENANT, keyring=RING,
                       clock=lambda: NOW,
                       names=names)  # fmt: skip
    first = run(made.sending())
    assert run(made.sending()) is first
    assert asked == [1]
    pages = made.sends()
    page = run(pages.page(WORKSPACE.workspace_id, OWNER))
    assert (page.may_read, page.senders, page.sends) == (True, {}, ())
    with pytest.raises(PasskeyError):
        run(pages.options(WORKSPACE.workspace_id, uuid4(), OWNER))
    outcome = run(pages.send(WORKSPACE.workspace_id, uuid4(), None, principal=OWNER))
    assert outcome.code.value == "email.unknown_draft"


def test_without_a_name_list_the_sender_still_exists_but_refuses_every_send() -> None:
    made = wiring()
    assert run(made.sending())._names is None  # no list: every send is refused


def test_the_desk_offers_adding_and_stopping_a_sender() -> None:
    control = wiring().desk().control(WORKSPACE, AttemptLimiter())
    common: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}
    sender_id = "5" * 12 + "-" + "s" * 32 + ".apps.google" + "usercontent.com"  # made up
    with pytest.raises(PasskeyError):  # no reader here: a sender cannot be added
        run(control.sender_options("gmail", sender_id, SECRET))
    started = run(
        control.start_sender(
            "gmail", sender_id, SECRET, None, redirect_uri="http://localhost/cb", binding="b", **common
        )
    )
    assert started.verdict is OAuthVerdict.NEEDS_PASSKEY
    assert run(control.disconnect_sender("gmail", **common)).verdict is OAuthVerdict.SENDER_NOT_CONNECTED


def test_outlooks_shared_mailbox_permission_reaches_the_reader_the_sender_and_the_email_tab() -> None:
    shared = frozenset({"https://graph.microsoft.com/Mail.Read.Shared"})
    made = wiring(_ListPool())
    assert made.readers["outlook"].shared_scopes == made.send_plans["outlook"].shared_scopes == shared
    assert made.readers["gmail"].shared_scopes == made.send_plans["gmail"].shared_scopes == frozenset()
    desk = made.shared()
    page = run(desk.page(WORKSPACE.workspace_id, OWNER))
    assert (page.may_read, page.may_change, page.connections) == (True, True, ())  # nothing connected here
    with pytest.raises(PasskeyError):  # not connected: nothing to sign
        run(desk.options(WORKSPACE.workspace_id, "outlook", "help@example.com", "add", OWNER))
    added = run(desk.add(WORKSPACE.workspace_id, "outlook", "help@example.com", None, principal=OWNER))
    assert added.verdict.value == "email_shared.not_connected"
    removed = run(desk.remove(WORKSPACE.workspace_id, "outlook", "help@example.com", None, principal=OWNER))
    assert removed.verdict.value == "email_shared.needs_passkey"
    assert run(made._shared_mailboxes()) is run(made._shared_mailboxes())  # made once
    control = made.desk().control(WORKSPACE, AttemptLimiter())
    client_id = "0000aaaa-11bb-4cc2-8dd3-eeeeee444444"
    options = run(control.start_options("outlook", client_id, SECRET, tenant="common", shared=True))
    assert options == {"challenge": "x"}
    common: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}
    started = run(control.start("outlook", client_id, SECRET, None, redirect_uri="http://localhost/cb",
                                binding="b", tenant="common", shared=True, **common))  # fmt: skip
    assert started.verdict is OAuthVerdict.NEEDS_PASSKEY


def test_the_lazy_control_passes_the_shared_reply_choice_on() -> None:
    SENDER = "0000bbbb-22cc-4dd3-8ee4-ffffff555555"  # noqa: N806  # a made-up sender app id
    # The live app reaches the sender's sign-in through this wrapper: a dropped "shared" would silently
    # add a sender without "Also reply from shared mailboxes" (ADR-SEC-002 amendment b).
    seen: list[tuple[str, object, object, bool]] = []

    class Control:
        async def sender_options(
            self, connector: str, client_id: str, client_secret: object, **kwargs: object
        ) -> dict[str, object]:
            seen.append(("options", client_id, kwargs["tenant"], bool(kwargs["shared"])))
            return {}

        async def start_sender(
            self, connector: str, client_id: str, client_secret: object, credential: object, **kwargs: object
        ) -> str:
            seen.append(("start", client_id, kwargs["tenant"], bool(kwargs["shared"])))
            return "started"

    async def made() -> Any:
        return Control()

    later = _Later(SimpleNamespace(workspace_id=uuid4()), made)  # type: ignore[arg-type]

    async def body() -> None:
        await later.sender_options("outlook", SENDER, SECRET, tenant="organizations", shared=True)
        await later.start_sender(
            "outlook", SENDER, SECRET, None, principal=None, channel=Channel.DASHBOARD, now=datetime.now(UTC),  # type: ignore[arg-type]
            redirect_uri="https://app.example/cb", binding="b", tenant="organizations", shared=True,
        )  # fmt: skip

    asyncio.run(body())
    # The sender's own app (ADR-SEC-002 amendment c) and its directory are passed on too.
    assert seen == [("options", SENDER, "organizations", True), ("start", SENDER, "organizations", True)]
