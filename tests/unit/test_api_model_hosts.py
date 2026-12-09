"""The model hosts routes: list, test, add, trust, move a job, remove (ADR-046 slices 1 and 4).

Never an address, a key or a slot's name goes back to the page; a change that needs a passkey answers
``model_hosts.needs_passkey`` until signed; each refusal is a code with its own status. The real
database and policy are behind them in ``tests/integration/test_model_host_control.py``.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import HostDraft, HostSummary, HostVerdict
from agentzaaheen.core.policy.model_test import HostTestReport
from agentzaaheen.core.store import StoreError, StoreErrorCode

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
OURS = HostSummary(
    label="local-gemma",
    kind="openai_compatible",
    host="models.example.com",
    trust="private",
    uses=("chat", "embed", "search"),
    jobs=("level2", "level2b", "embed", "search"),
    context_tokens=None,
    embed_dims=None,
    verdict=None,
    tested_at=None,
    data_allowed=True,
    imported=True,
)
TESTED = HostSummary(
    label="office-gpu",
    kind="openai_compatible",
    host="gpu.example.com",
    trust="cloud",
    uses=("chat",),
    jobs=(),
    context_tokens=16384,
    embed_dims=768,
    verdict="model_host.passed",
    tested_at=NOW,
    warnings=("model_host.warn_context_small",),
    known_cloud=False,
)
PASSED_REPORT = HostTestReport(
    "office-gpu",
    "gpu.example.com",
    "model_host.passed",
    "done",
    models=("qwen3:8b",),
    context_tokens=32768,
    warnings=("model_host.warn_models_not_listed",),
    tested_at=NOW,
)
FAKE_KEY = "fake-key-" + "c3" * 10  # built here, never a real key
DRAFT = {
    "label": "office-gpu",
    "kind": "openai_compatible",
    "base_url": "https://gpu.example.com",
    "upstream_model": "qwen3:8b",
    "uses": ["chat"],
    "auth": "bearer",
    "api_key": FAKE_KEY,
}
OPTIONS = {"challenge": "abc"}


class FakeHosts:
    """The routes' work, recorded, with an answer chosen per test."""

    def __init__(self, hosts: list[HostSummary]) -> None:
        self.hosts = hosts
        self.broken = False
        self.verdict = HostVerdict.DONE
        self.report: HostTestReport | None = PASSED_REPORT
        self.refuse_options: str | None = None
        self.calls: list[tuple[Any, ...]] = []

    async def read(self) -> list[HostSummary]:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return self.hosts

    async def test(self, draft: HostDraft) -> tuple[HostVerdict, HostTestReport | None]:
        self.calls.append(("test", draft))
        return self.verdict, self.report

    async def retest(self, label: str) -> tuple[HostVerdict, HostTestReport | None]:
        self.calls.append(("retest", label))
        return self.verdict, self.report

    def _options(self, *what: object) -> dict[str, object]:
        self.calls.append(("options", *what))
        if self.refuse_options is not None:
            raise PasskeyError(self.refuse_options)
        return dict(OPTIONS)

    async def add_options(self, draft: HostDraft) -> dict[str, object]:
        return self._options("add", draft)

    async def add(self, draft: HostDraft, credential: dict[str, object] | None) -> HostVerdict:
        self.calls.append(("add", draft, credential))
        return self.verdict

    async def trust_options(self, label: str, attested: bool) -> dict[str, object]:
        return self._options("trust", label, attested)

    async def trust(
        self,
        label: str,
        attested: bool,
        credential: dict[str, object] | None,
    ) -> HostVerdict:
        self.calls.append(("trust", label, attested, credential))
        return self.verdict

    async def distrust(self, label: str) -> HostVerdict:
        self.calls.append(("distrust", label))
        return self.verdict

    async def assign_options(self, job: str, label: str) -> dict[str, object]:
        return self._options("assign", job, label)

    async def assign(self, job: str, label: str, credential: dict[str, object] | None) -> HostVerdict:
        self.calls.append(("assign", job, label, credential))
        return self.verdict

    async def remove(self, label: str) -> HostVerdict:
        self.calls.append(("remove", label))
        return self.verdict


def client(hosts: FakeHosts | None) -> TestClient:
    """Our own page: same origin, our header, JSON (every change route refuses anything else)."""
    ours = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1", "Content-Type": "application/json"}
    return TestClient(
        create_app(SamplePortfolio(NOW), model_hosts=hosts), base_url="http://127.0.0.1", headers=ours
    )


def test_without_a_database_the_list_is_empty_and_nothing_can_change() -> None:
    page = client(None)
    assert page.get("/api/model-hosts").json() == {"switches": False, "hosts": [], "rereading": None}
    answer = page.post("/api/model-hosts/test", json=DRAFT)
    assert (answer.status_code, answer.json()) == (503, {"detail": "model_hosts.read_only"})


def test_each_host_shows_its_label_kind_host_name_trust_uses_jobs_and_last_test() -> None:
    answer = client(FakeHosts([OURS, TESTED])).get("/api/model-hosts")
    assert answer.status_code == 200
    assert answer.json() == {
        "switches": True,
        "hosts": [
            {
                "label": "local-gemma",
                "kind": "openai_compatible",
                "host": "models.example.com",
                "trust": "private",
                "uses": ["chat", "embed", "search"],
                "jobs": ["level2", "level2b", "embed", "search"],
                "context_tokens": None,
                "embed_dims": None,
                "verdict": None,
                "tested_at": None,
                "warnings": [],
                "data_allowed": True,
                "known_cloud": False,
                "imported": True,
                "price_in_usd": None,
                "price_out_usd": None,
            },
            {
                "label": "office-gpu",
                "kind": "openai_compatible",
                "host": "gpu.example.com",
                "trust": "cloud",
                "uses": ["chat"],
                "jobs": [],
                "context_tokens": 16384,
                "embed_dims": 768,
                "verdict": "model_host.passed",
                "tested_at": "2026-12-06T09:00:00Z",
                "warnings": ["model_host.warn_context_small"],
                "data_allowed": False,
                "known_cloud": False,
                "imported": False,
                "price_in_usd": None,
                "price_out_usd": None,
            },
        ],
        "rereading": None,
    }


def test_a_fresh_install_lists_no_host() -> None:
    assert client(FakeHosts([])).get("/api/model-hosts").json() == {
        "switches": True,
        "hosts": [],
        "rereading": None,
    }


class Rereading:
    """The re-reading job's progress, as the page asks it (ADR-046 slice 5)."""

    def __init__(self, found: tuple[int, int] | None) -> None:
        self.found = found

    def progress(self) -> tuple[int, int] | None:
        return self.found


@pytest.mark.parametrize(("found", "shown"), [((120, 1602), {"done": 120, "total": 1602}), (None, None)])
def test_the_list_says_how_far_re_reading_for_a_new_meaning_model_is(
    found: tuple[int, int] | None, shown: dict[str, int] | None
) -> None:
    app = create_app(SamplePortfolio(NOW), model_hosts=FakeHosts([]), rereading=Rereading(found))
    assert TestClient(app, base_url="http://127.0.0.1").get("/api/model-hosts").json()["rereading"] == shown


def test_a_database_that_does_not_answer_is_a_503_with_a_code() -> None:
    fake = FakeHosts([OURS])
    fake.broken = True
    answer = client(fake).get("/api/model-hosts")
    assert (answer.status_code, answer.json()) == (503, {"detail": "model_hosts.store_unavailable"})


def test_a_test_of_values_not_saved_says_what_it_found_and_never_the_key() -> None:
    fake = FakeHosts([])
    answer = client(fake).post("/api/model-hosts/test", json=DRAFT)
    assert answer.status_code == 200
    assert answer.json() == {
        "passed": True,
        "verdict": "model_host.passed",
        "stage": "done",
        "code": None,
        "status": None,
        "models": ["qwen3:8b"],
        "context_tokens": 32768,
        "embed_dims": None,
        "search_results": None,
        "warnings": ["model_host.warn_models_not_listed"],
    }
    assert FAKE_KEY not in answer.text
    ((_, draft),) = fake.calls
    assert (draft.label, draft.base_url, draft.uses, draft.auth) == (
        "office-gpu",
        "https://gpu.example.com",
        frozenset({"chat"}),
        "bearer",
    )
    assert draft.secrets.api_key is not None
    assert draft.secrets.api_key.get_secret_value() == FAKE_KEY


def test_the_access_token_reaches_the_policy_as_two_parts() -> None:
    fake = FakeHosts([])
    sent = {**DRAFT, "auth": "bearer_access", "access_id": "1" * 32 + ".access", "access_secret": "e" * 64}
    client(fake).post("/api/model-hosts/test", json=sent)
    ((_, draft),) = fake.calls
    assert draft.secrets.access_id == "1" * 32 + ".access"
    assert draft.secrets.access_secret is not None


@pytest.mark.parametrize(
    ("verdict", "status"),
    [
        (HostVerdict.RATE_LIMITED, 429),
        (HostVerdict.NOT_ALLOWED, 403),
        (HostVerdict.BAD_ADDRESS, 422),
        (HostVerdict.UNKNOWN_HOST, 404),
    ],
)
def test_a_test_that_did_not_run_is_a_code_with_its_status(verdict: HostVerdict, status: int) -> None:
    fake = FakeHosts([])
    fake.verdict, fake.report = verdict, None
    answer = client(fake).post("/api/model-hosts/test", json=DRAFT)
    assert (answer.status_code, answer.json()) == (status, {"detail": verdict.value})


def test_a_saved_host_is_tested_again_by_its_label() -> None:
    fake = FakeHosts([TESTED])
    answer = client(fake).post("/api/model-hosts/office-gpu/test")
    assert answer.json()["passed"] is True
    assert fake.calls == [("retest", "office-gpu")]


def test_adding_needs_a_passkey_then_lists_the_hosts() -> None:
    fake = FakeHosts([TESTED])
    page = client(fake)
    assert page.post("/api/model-hosts/options", json=DRAFT).json() == {"options": OPTIONS}
    fake.verdict = HostVerdict.NEEDS_PASSKEY
    unsigned = page.post("/api/model-hosts", json=DRAFT)
    assert (unsigned.status_code, unsigned.json()) == (409, {"detail": "model_hosts.needs_passkey"})
    fake.verdict = HostVerdict.DONE
    signed = page.post("/api/model-hosts", json={**DRAFT, "credential": {"id": "x"}})
    assert signed.status_code == 200
    assert [h["label"] for h in signed.json()["hosts"]] == ["office-gpu"]
    assert fake.calls[-1][2] == {"id": "x"}
    assert FAKE_KEY not in signed.text


def test_options_refused_first_say_why_with_a_code() -> None:
    fake = FakeHosts([])
    fake.refuse_options = HostVerdict.NEEDS_TEST.value
    answer = client(fake).post("/api/model-hosts/options", json=DRAFT)
    assert (answer.status_code, answer.json()) == (409, {"detail": "model_hosts.needs_test"})
    fake.refuse_options = HostVerdict.BAD_KEY.value
    assert client(fake).post("/api/model-hosts/options", json=DRAFT).status_code == 422
    fake.refuse_options = "passkey.bad_purpose"  # not one of ours: still only a code
    assert client(fake).post("/api/model-hosts/options", json=DRAFT).json() == {
        "detail": "passkey.bad_purpose"
    }


def test_a_refused_key_is_never_echoed() -> None:
    fake = FakeHosts([])
    fake.verdict = HostVerdict.BAD_KEY
    answer = client(fake).post("/api/model-hosts", json={**DRAFT, "api_key": "short"})
    assert (answer.status_code, answer.json()) == (422, {"detail": "model_hosts.bad_key"})
    assert "short" not in answer.text


def test_marking_private_carries_the_attestation_and_the_signature() -> None:
    fake = FakeHosts([TESTED])
    page = client(fake)
    assert page.post("/api/model-hosts/office-gpu/trust/options", json={"attested": True}).json() == {
        "options": OPTIONS
    }
    done = page.post("/api/model-hosts/office-gpu/trust", json={"attested": True, "credential": {"id": "x"}})
    assert done.status_code == 200
    assert fake.calls[-1] == ("trust", "office-gpu", True, {"id": "x"})
    fake.verdict = HostVerdict.NOT_ALLOWED  # an admin: only the owner may
    refused = page.post("/api/model-hosts/office-gpu/trust", json={"attested": True})
    assert (refused.status_code, refused.json()) == (403, {"detail": "model_hosts.not_allowed"})


def test_an_unticked_attestation_defaults_to_false() -> None:
    fake = FakeHosts([TESTED])
    client(fake).post("/api/model-hosts/office-gpu/trust", json={})
    assert fake.calls[-1] == ("trust", "office-gpu", False, None)


def test_taking_trust_away_and_removing_need_no_passkey() -> None:
    fake = FakeHosts([TESTED])
    page = client(fake)
    assert page.post("/api/model-hosts/office-gpu/distrust").status_code == 200
    assert page.post("/api/model-hosts/office-gpu/remove").status_code == 200
    assert fake.calls == [("distrust", "office-gpu"), ("remove", "office-gpu")]
    fake.verdict = HostVerdict.STILL_ASSIGNED
    refused = page.post("/api/model-hosts/office-gpu/remove")
    assert (refused.status_code, refused.json()) == (409, {"detail": "model_hosts.still_assigned"})


def test_moving_a_job_names_the_job_and_the_host() -> None:
    fake = FakeHosts([TESTED])
    page = client(fake)
    assert page.post("/api/model-jobs/level2/options", json={"label": "office-gpu"}).json() == {
        "options": OPTIONS
    }
    moved = page.post("/api/model-jobs/level2", json={"label": "office-gpu", "credential": {"id": "x"}})
    assert moved.status_code == 200
    assert fake.calls[-1] == ("assign", "level2", "office-gpu", {"id": "x"})
    fake.verdict = HostVerdict.BAD_JOB
    assert page.post("/api/model-jobs/level9", json={"label": "office-gpu"}).status_code == 422


def test_a_change_from_another_site_is_refused() -> None:
    fake = FakeHosts([TESTED])
    answer = client(fake).post(
        "/api/model-hosts/office-gpu/distrust", headers={"Origin": "https://evil.example"}
    )
    assert answer.status_code == 403
    assert fake.calls == []


def test_a_database_down_during_a_change_is_a_503() -> None:
    class Down(FakeHosts):
        async def remove(self, label: str) -> HostVerdict:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    answer = client(Down([])).post("/api/model-hosts/office-gpu/remove")
    assert (answer.status_code, answer.json()) == (503, {"detail": "model_hosts.store_unavailable"})


def test_the_openai_door_needs_no_address_and_its_price_reaches_the_policy_and_the_list() -> None:
    priced = replace(TESTED, label="gpt", kind="openai_cloud", host="api.openai.com", known_cloud=True,
                     price_in_usd="0.15", price_out_usd="0.6")  # fmt: skip
    fake = FakeHosts([priced])
    door = {"label": "gpt", "kind": "openai_cloud", "upstream_model": "gpt-model", "uses": ["chat"],
            "auth": "bearer", "api_key": FAKE_KEY, "price_in": "0.15", "price_out": "0.6"}  # fmt: skip
    page = client(fake)
    assert page.post("/api/model-hosts/test", json=door).status_code == 200
    ((_, draft),) = fake.calls
    assert (draft.kind, draft.base_url, draft.price_in, draft.price_out) == (
        "openai_cloud",
        "",
        "0.15",
        "0.6",
    )
    shown = page.get("/api/model-hosts").json()["hosts"][0]
    assert (shown["price_in_usd"], shown["price_out_usd"]) == ("0.15", "0.6")


def test_a_bad_price_is_a_422_with_its_code() -> None:
    fake = FakeHosts([])
    fake.verdict, fake.report = HostVerdict.BAD_PRICE, None
    answer = client(fake).post("/api/model-hosts/test", json={**DRAFT, "price_in": "free", "price_out": "1"})
    assert (answer.status_code, answer.json()) == (422, {"detail": "model_hosts.bad_price"})
