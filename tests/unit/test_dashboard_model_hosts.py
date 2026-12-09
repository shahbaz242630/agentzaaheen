"""The laptop's side of Customize → Models (tools/dashboard_models.py, ADR-046 slice 4).

- ``data_allowed`` is asked at the moment of use (:class:`LiveGate`), against the rows as they are
  then: a stale, refused, replaced, distrusted or moved host closes at once; a fresh pass opens again
  without a restart; rows that cannot be read say no.
- Email triage's model and ``email.read`` are asked and offered only while the gate is open.
- A host added on the page opens its own vault slots; the chat may reach it by its own name.
- The Test sends a key pasted for it to that host only, and probes a customer's own machine with the
  wider (still guarded) address rules.
- The Models routes act as the person signed in.

No real network and no real database.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.folder_passages import FOLDER_SEARCH_SPEC
from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import (
    HostDraft,
    HostSecrets,
    HostVerdict,
    ModelHost,
    ModelRoutes,
    RunTools,
    Target,
    resolve,
)
from agentzaaheen.core.policy.model_host_control import slot_ref
from agentzaaheen.core.policy.model_hosts import ACCESS_REF, KEY_REF
from agentzaaheen.core.policy.model_routes import PASSED, allowed_now, same_host
from agentzaaheen.core.policy.model_trust import url_hash
from agentzaaheen.core.runner.email_triage import DATA_CLOSED, ModelFailure
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import HostTie, ModelHostRow, StoreError, StoreErrorCode
from tests.fixtures.principals import ADMIN, OWNER, acting_as
from tests.unit.test_log_door_lines import lines
from tests.unit.test_model_routes import (
    FAKE_KEY,
    FAKE_OWN_ID,
    FAKE_OWN_KEY,
    Switches,
    _chat_once,
    _imported,
    _routes,
)
from tools.dashboard_models import (
    OUR_MODEL_HOST,
    GatedClassifier,
    LaptopModelHosts,
    LiveGate,
    flag_routes,
    gated_tools,
    host_opener,
    host_slots,
    model_reach,
    probe_opener,
    rows_now,
)

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
GPU = UUID("00000000-0000-4000-8000-00000000b001")
PASTED_KEY = "pasted-key-" + "e5" * 10  # built here, never a real key


def run[T](awaited: Awaitable[T]) -> T:
    """Wait for one awaitable outside any event loop."""

    async def body() -> T:
        return await awaited

    return asyncio.run(body())


def _added(**over: Any) -> ModelHostRow:
    """A host the owner added and marked private, tested an hour ago."""
    row = ModelHostRow(
        host_id=GPU,
        label="office-gpu",
        kind="openai_compatible",
        base_url="https://gpu.example.com",
        upstream_model="qwen3:8b",
        uses=frozenset({"chat", "embed", "search"}),
        trust="private",
        auth="bearer_access",
        key_ref=slot_ref(GPU, "api_key"),
        access_ref=slot_ref(GPU, "access_token"),
        changed_by=OWNER.actor,
        changed_at=NOW,
        created_at=NOW,
        verdict=PASSED,
        tested_at=NOW - timedelta(hours=1),
        step_up_at=NOW,
    )
    return replace(row, **over)


class Rows:
    """The tenant's rows "now", changed between calls by the test."""

    def __init__(self, routes: ModelRoutes | None) -> None:
        self.routes = routes
        self.broken = False

    async def __call__(self) -> ModelRoutes | None:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return self.routes


def _gate(rows: Rows, started: ModelRoutes | None = None) -> LiveGate:
    gate = LiveGate(started or _routes(_added()), clock=lambda: NOW)
    gate.connect(rows)
    return gate


def test_the_gate_opens_for_the_very_host_in_use_while_its_row_may_have_the_data() -> None:
    rows = Rows(_routes(_added()))
    gate = _gate(rows)
    host = run(gate.private_chat())
    assert host is not None
    assert host.host_id == GPU
    assert run(gate.chat_open())
    assert run(gate.search_open())
    assert run(gate.chat_tie()) == HostTie(GPU, url_hash("https://gpu.example.com"))


@pytest.mark.parametrize(
    "now_row",
    [
        _added(tested_at=NOW - timedelta(days=8)),  # the test went stale
        _added(verdict="model_host.refused_auth"),  # the daily re-test refused it
        _added(trust="cloud"),  # its trust was taken away (in real use, a new row)
        _added(host_id=uuid4()),  # replaced: a new row
    ],
)
def test_the_gate_closes_at_once_when_the_row_changes(now_row: ModelHostRow) -> None:
    rows = Rows(_routes(now_row))
    gate = _gate(rows)
    assert run(gate.private_chat()) is None
    assert not run(gate.chat_open())


def test_a_fresh_pass_opens_again_without_a_restart() -> None:
    rows = Rows(_routes(_added(tested_at=NOW - timedelta(days=8))))
    gate = _gate(rows)
    assert not run(gate.chat_open())
    rows.routes = _routes(_added(tested_at=NOW - timedelta(minutes=1)))
    assert run(gate.chat_open())


def test_a_job_moved_elsewhere_closes_the_host_still_in_use() -> None:
    other = _added(host_id=uuid4(), label="other-gpu", base_url="https://other.example.com")
    moved = resolve([_added(), other], {"level2": other.host_id, "search": GPU})
    gate = _gate(Rows(moved))
    assert not run(gate.chat_open())  # the client was built for office-gpu; level2 is now other-gpu
    assert run(gate.chat_tie()) is None
    assert run(gate.search_open())


def test_rows_that_cannot_be_read_say_no(capsys: pytest.CaptureFixture[str]) -> None:
    rows = Rows(_routes(_added()))
    rows.broken = True
    gate = _gate(rows)
    assert not run(gate.chat_open())
    assert run(gate.chat_tie()) is None
    (line,) = lines(capsys, "model_hosts_read_failed")[-1:]
    assert line["code"] == "store.unavailable"


def test_with_no_rows_now_only_the_flags_routes_stand() -> None:
    flag = flag_routes(f"https://{OUR_MODEL_HOST}", lambda: NOW)
    assert run(_gate(Rows(None), flag).chat_open())  # the untested import exception, as before
    assert not run(_gate(Rows(None)).chat_open())  # rows decided at start and are gone: closed
    no_db = LiveGate(flag, clock=lambda: NOW)  # never connected: the start's routes stand
    assert run(no_db.chat_open())


def test_allowed_now_needs_a_host_in_use_and_rows() -> None:
    routes = _routes(_added())
    host = routes.chat
    assert host is not None
    assert allowed_now(None, routes, "level2", "customer_data", now=NOW) is None
    assert allowed_now(host, None, "level2", "customer_data", now=NOW) is None
    assert allowed_now(host, routes, "level3", "customer_data", now=NOW) is None
    assert allowed_now(host, routes, "level2", "customer_data", now=NOW) == host
    assert same_host(host, replace(host, verdict=None))  # test findings do not make it another host
    assert not same_host(host, replace(host, upstream_model="qwen3:14b"))


def test_rows_now_reads_the_laptop_tenants_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    class Laptop:
        async def database(self) -> str:
            return "db"

    async def fake_read(db: object, tenant: UUID) -> ModelRoutes | None:
        seen.append((db, tenant))
        return None

    monkeypatch.setattr("tools.dashboard_models.read_routes", fake_read)
    assert run(rows_now(Laptop())()) is None  # type: ignore[arg-type]  # a stand-in
    assert seen[0][0] == "db"  # type: ignore[index]


# ---------------------------------------------------------------- email triage and email.read


class Model:
    label = "office-gpu"

    def __init__(self) -> None:
        self.asked = 0

    async def classify(self, ref: UUID, subject: str, body: str | None) -> ModelFailure:
        self.asked += 1
        return ModelFailure("error", "net.unavailable")


def test_email_triage_asks_the_model_only_while_the_gate_is_open(capsys: pytest.CaptureFixture[str]) -> None:
    model = Model()
    state = {"open": False}

    async def gate() -> bool:
        return state["open"]

    classifier = GatedClassifier(model, gate)
    assert classifier.label == "office-gpu"
    assert run(classifier.classify(uuid4(), "subject", "body")) == ModelFailure("closed", DATA_CLOSED)
    assert model.asked == 0
    assert lines(capsys, "model_host_data_closed")[-1]["use"] == "email triage"
    state["open"] = True
    run(classifier.classify(uuid4(), "subject", "body"))
    assert model.asked == 1


def test_email_read_is_offered_and_run_only_while_the_gate_is_open() -> None:
    state = {"open": False}
    spec = FOLDER_SEARCH_SPEC.model_copy(update={"name": "email.read"})  # a customer-PII read tool

    async def gate() -> bool:
        return state["open"]

    async def read(args: Mapping[str, object], target: Target | None) -> str:
        return "an email"

    async def tools_for(workspace_id: UUID) -> RunTools:
        return RunTools({"email.read": spec}, {"email.read": read})

    offered = gated_tools(gate, tools_for)
    assert run(offered(uuid4())) == RunTools()
    state["open"] = True
    tools = run(offered(uuid4()))
    assert set(tools.specs) == {"email.read"}
    assert run(tools.runs["email.read"]({}, None)) == "an email"
    state["open"] = False  # closed while the run goes on: the next call is refused
    with pytest.raises(SourceError):
        run(tools.runs["email.read"]({}, None))


def test_our_search_sends_no_words_while_its_host_is_closed() -> None:
    from tools.dashboard import OurSearch  # noqa: PLC0415  # the dashboard is heavy to import

    def never(request: httpx.Request) -> httpx.Response:  # pragma: no cover  # nothing may be sent
        raise AssertionError("no words may leave")

    async def closed() -> bool:
        return False

    ours = flag_routes(f"https://{OUR_MODEL_HOST}", lambda: NOW).search
    assert ours is not None
    search = OurSearch(ours, httpx.MockTransport(never), gate=closed)
    search.connect(Switches())  # type: ignore[arg-type]  # a stand-in
    with pytest.raises(NetError) as caught:
        run(search.search("status pages"))
    assert caught.value.net_code is NetErrorCode.BLOCKED


# ---------------------------------------------------------------- a host's own slots, and reaching it


def test_a_host_added_on_the_page_opens_its_own_slots_for_each_call() -> None:
    host = _routes(_added()).chat
    assert host is not None
    switches = Switches()
    allowed, access, key = model_reach(host, switches)
    assert allowed == frozenset({OUR_MODEL_HOST, "gpu.example.com"})
    assert access is not None
    assert key is not None
    token = run(access())
    assert token.client_id == FAKE_OWN_ID
    assert run(key()).get_secret_value() == FAKE_OWN_KEY
    assert switches.opened == [f"access_token:{GPU}", f"api_key:{GPU}"]


def test_a_slot_of_the_wrong_kind_or_another_shape_stops_the_call() -> None:
    swapped = _routes(_added(key_ref=slot_ref(GPU, "access_token"), access_ref=slot_ref(GPU, "api_key"))).chat
    assert swapped is not None
    access, key = host_slots(swapped, Switches())
    assert access is not None
    assert key is not None
    for source in (access, key):
        with pytest.raises(SourceError):
            run(source())


def test_the_imported_host_is_still_reached_only_at_our_server() -> None:
    imported = _routes(_imported("https://models.example.com")).chat
    assert imported is not None
    allowed, _, _ = model_reach(imported, Switches())
    assert allowed == frozenset({OUR_MODEL_HOST})


# ---------------------------------------------------------------- the Test's probe


async def lan(host: str) -> Sequence[str]:
    """A compose service name on the private network."""
    return ["10.0.0.7"]


def test_a_test_of_unsaved_values_sends_the_pasted_key_to_that_host_only() -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"n_ctx": 32768})

    host = ModelHost("office-gpu", "openai_compatible", "http://ollama:11434", "qwen3:8b", "cloud",
                     frozenset({"chat"}))  # fmt: skip
    opener = host_opener(None, transport=httpx.MockTransport(server), resolver=lan)
    secrets = HostSecrets(api_key=SecretStr(PASTED_KEY))

    async def body() -> int | None:
        probe = await opener(host, secrets)
        try:
            return await probe.props_context()
        finally:
            await probe.aclose()

    assert run(body()) == 32768  # a cloud-trust row on the LAN: probed with a customer's own rules
    assert seen[0].headers["Authorization"] == f"Bearer {PASTED_KEY}"
    assert seen[0].url.host == "10.0.0.7"


def test_a_pasted_access_token_goes_as_cloudflares_two_headers() -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"n_ctx": 32768})

    async def public(host: str) -> Sequence[str]:
        return ["104.16.0.9"]

    host = ModelHost("office-gpu", "openai_compatible", "https://gpu.example.com", "m", "cloud",
                     frozenset({"chat"}))  # fmt: skip
    secrets = HostSecrets(SecretStr(PASTED_KEY), FAKE_OWN_ID, SecretStr("e" * 64))
    opener = host_opener(Switches(), transport=httpx.MockTransport(server), resolver=public)

    async def body() -> None:
        probe = await opener(host, secrets)
        try:
            await probe.props_context()
        finally:
            await probe.aclose()

    run(body())
    assert seen[0].headers["CF-Access-Client-Id"] == FAKE_OWN_ID
    assert seen[0].headers["Authorization"] == f"Bearer {PASTED_KEY}"


def test_a_known_cloud_is_probed_with_the_strict_rules() -> None:
    def never(request: httpx.Request) -> httpx.Response:  # pragma: no cover  # nothing may be sent
        raise AssertionError("refused before anything is sent")

    host = ModelHost("cloudy", "openai_compatible", "http://api.openai.com:8080", "m", "cloud",
                     frozenset({"chat"}))  # fmt: skip
    with pytest.raises(NetError) as caught:
        run(host_opener(None, transport=httpx.MockTransport(never), resolver=lan)(host, HostSecrets()))
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_without_slots_a_saved_host_that_names_one_is_refused() -> None:
    host = _routes(_added()).chat
    assert host is not None

    async def public(name: str) -> Sequence[str]:
        return ["104.16.0.9"]

    async def body() -> None:
        probe = await host_opener(None, transport=None, resolver=public)(host, None)
        try:
            await probe.models()
        finally:
            await probe.aclose()

    with pytest.raises(NetError) as caught:
        run(body())
    assert caught.value.net_code is NetErrorCode.AUTH


# ---------------------------------------------------------------- the routes act as the signed-in person


class Control:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def test(self, draft: HostDraft, *, principal: Any) -> tuple[HostVerdict, None]:
        self.calls.append(("test", principal))
        return HostVerdict.DONE, None

    async def retest(self, label: str, *, principal: Any) -> tuple[HostVerdict, None]:
        self.calls.append(("retest", label, principal))
        return HostVerdict.DONE, None

    async def add_options(self, draft: HostDraft) -> dict[str, object]:
        self.calls.append(("add_options",))
        return {}

    async def add(self, draft: HostDraft, credential: object, *, principal: Any) -> HostVerdict:
        self.calls.append(("add", credential, principal))
        return HostVerdict.DONE

    async def trust_options(self, label: str, *, attested: bool) -> dict[str, object]:
        self.calls.append(("trust_options", label, attested))
        return {}

    async def trust(self, label: str, *, attested: bool, credential: object, principal: Any) -> HostVerdict:
        self.calls.append(("trust", label, attested, credential, principal))
        return HostVerdict.DONE

    async def distrust(self, label: str, *, principal: Any) -> HostVerdict:
        self.calls.append(("distrust", label, principal))
        return HostVerdict.DONE

    async def assign_options(self, job: str, label: str) -> dict[str, object]:
        self.calls.append(("assign_options", job, label))
        return {}

    async def assign(self, job: str, label: str, credential: object, *, principal: Any) -> HostVerdict:
        self.calls.append(("assign", job, label, credential, principal))
        return HostVerdict.DONE

    async def remove(self, label: str, *, principal: Any) -> HostVerdict:
        self.calls.append(("remove", label, principal))
        return HostVerdict.DONE

    async def hosts(self) -> list[object]:
        return []


class Laptop:
    def __init__(self) -> None:
        self.control = Control()

    async def model_host_control(self) -> Control:
        return self.control

    async def model_hosts(self) -> list[object]:
        return []


def test_the_models_routes_act_as_the_person_signed_in() -> None:
    laptop = Laptop()
    hosts = LaptopModelHosts(laptop)  # type: ignore[arg-type]  # a stand-in
    draft = HostDraft("office-gpu", "openai_compatible", "https://gpu.example.com", "m", frozenset({"chat"}),
                      "none")  # fmt: skip

    async def body() -> None:
        assert await hosts.read() == []
        await acting_as(ADMIN, hosts.test(draft))
        await acting_as(ADMIN, hosts.retest("office-gpu"))
        await hosts.add_options(draft)
        await acting_as(ADMIN, hosts.add(draft, {"id": "x"}))
        await hosts.trust_options("office-gpu", True)
        await acting_as(OWNER, hosts.trust("office-gpu", True, {"id": "y"}))
        await acting_as(ADMIN, hosts.distrust("office-gpu"))
        await hosts.assign_options("level2", "office-gpu")
        await acting_as(ADMIN, hosts.assign("level2", "office-gpu", {"id": "z"}))
        await acting_as(ADMIN, hosts.remove("office-gpu"))

    asyncio.run(body())
    assert laptop.control.calls == [
        ("test", ADMIN),
        ("retest", "office-gpu", ADMIN),
        ("add_options",),
        ("add", {"id": "x"}, ADMIN),
        ("trust_options", "office-gpu", True),
        ("trust", "office-gpu", True, {"id": "y"}, OWNER),
        ("distrust", "office-gpu", ADMIN),
        ("assign_options", "level2", "office-gpu"),
        ("assign", "level2", "office-gpu", {"id": "z"}, ADMIN),
        ("remove", "office-gpu", ADMIN),
    ]


# ---------------------------------------------------------------- a model server on this machine, keyed


def _local(**over: Any) -> ModelHost:
    """Our server's own chat model at 127.0.0.1, imported with our model's key (``--model-key-local``)."""
    host = ModelHost("local-gemma", "openai_compatible", "http://127.0.0.1:8766", "local", "private",
                     frozenset({"chat"}), key_ref=KEY_REF, imported=True)  # fmt: skip
    return replace(host, **over)


async def loopback(host: str) -> Sequence[str]:
    return ["127.0.0.1"]


def test_a_model_server_on_this_machine_gets_our_model_s_key_for_each_call() -> None:
    switches = Switches()
    allowed, access, key = model_reach(_local(), switches)
    assert allowed == frozenset()  # plain http reaches no named host
    assert access is None
    assert key is not None
    request = _chat_once(_local(), switches)
    assert str(request.url) == "http://127.0.0.1:8766/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert "CF-Access-Client-Secret" not in request.headers
    assert switches.opened == ["key"]


def test_a_model_server_on_this_machine_without_a_key_slot_or_a_database_carries_nothing() -> None:
    assert model_reach(_local(key_ref=None), Switches()) == (frozenset(), None, None)
    assert model_reach(_local(), None) == (frozenset(), None, None)
    request = _chat_once(_local(key_ref=None), Switches())
    assert "authorization" not in request.headers


def test_cloudflare_s_token_named_on_a_model_server_on_this_machine_is_refused_never_sent() -> None:
    with pytest.raises(NetError) as caught:
        _chat_once(_local(access_ref=ACCESS_REF), Switches())
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_the_test_s_probe_sends_our_model_s_key_to_a_model_server_on_this_machine() -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"id": "local"}]})

    switches = Switches()
    opener = probe_opener(switches, transport=httpx.MockTransport(server), resolver=loopback)

    async def body() -> None:
        probe = await opener(_local())
        try:
            await probe.models()
        finally:
            await probe.aclose()

    run(body())
    assert seen[0].headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert seen[0].url.port == 8766
    assert switches.opened == ["key"]
