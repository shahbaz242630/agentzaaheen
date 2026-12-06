"""The model hosts route: read only, never an address, a key or a slot's name (ADR-046 slice 1).

The real database is behind it in ``tests/integration/test_model_hosts.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.policy import HostSummary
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
)


class FakeHosts:
    def __init__(self, hosts: list[HostSummary]) -> None:
        self.hosts = hosts
        self.broken = False

    async def read(self) -> list[HostSummary]:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return self.hosts


def client(hosts: FakeHosts | None) -> TestClient:
    return TestClient(create_app(SamplePortfolio(NOW), model_hosts=hosts), base_url="http://127.0.0.1")


def test_without_a_database_the_list_is_empty_and_says_so() -> None:
    assert client(None).get("/api/model-hosts").json() == {"switches": False, "hosts": []}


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
            },
        ],
    }


def test_a_fresh_install_lists_no_host() -> None:
    assert client(FakeHosts([])).get("/api/model-hosts").json() == {"switches": True, "hosts": []}


def test_a_database_that_does_not_answer_is_a_503_with_a_code() -> None:
    fake = FakeHosts([OURS])
    fake.broken = True
    answer = client(fake).get("/api/model-hosts")
    assert (answer.status_code, answer.json()) == (503, {"detail": "model_hosts.store_unavailable"})
