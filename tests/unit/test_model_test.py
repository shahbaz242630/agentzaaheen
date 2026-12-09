"""The model host Test (core/policy/model_test.py, ADR-046 slice 3): steps, verdicts, limit, re-test.

A fake probe answers each fixed request (or fails with a ``NetError``), so every guard is proven without
a network. The database is faked here; the real one is in ``tests/integration/test_model_test.py``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import ModelHost
from agentzaaheen.core.policy import model_test as mt
from agentzaaheen.core.policy.model_routes import PASSED
from agentzaaheen.core.policy.model_test import (
    REFUSED_ADDRESS,
    REFUSED_AUTH,
    REFUSED_BAD_ANSWER,
    REFUSED_EMBED_SIZE,
    REFUSED_KIND,
    REFUSED_REDIRECT,
    REFUSED_SMALL_CONTEXT,
    REFUSED_STATUS,
    REFUSED_UNAVAILABLE,
    WARN_CONTEXT_NOT_MEASURED,
    WARN_CONTEXT_SMALL,
    WARN_DRIFTED,
    WARN_MODELS_NOT_LISTED,
    WARN_OLLAMA_WINDOW,
    HostTestLimit,
    HostTestReport,
    ModelHostTest,
    due,
    record_test,
    retest_hosts,
    verdict_for,
)
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import HostFindings, ModelHostRow
from tests.integration.conftest import run

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
TENANT = uuid4()
URL_PATH_CANARY = "/v1/secret-path"
ANSWER_CANARY = "the-answer-text"
FAKE_KEY = "mk_" + "k" * 24


def host(**over: Any) -> ModelHost:
    base = ModelHost(
        label="office-gpu",
        kind="openai_compatible",
        base_url="https://gpu.example.com",
        upstream_model="qwen3:8b",
        trust="private",
        uses=frozenset({"chat", "embed", "search"}),
        key_ref="model:office/api_key",
        host_id=uuid4(),
    )
    return replace(base, **over)


@dataclass
class Listing:
    names: tuple[str, ...] = ("qwen3:8b",)
    contexts: dict[str, int] = field(default_factory=dict)

    def context_for(self, model: str) -> int | None:
        return self.contexts.get(model)


@dataclass
class FakeProbe:
    """Each answer is a value, or an exception to raise."""

    models_answer: Any = field(default_factory=Listing)
    props: Any = 16384
    ollama: Any = None
    completion: Any = "qwen3-8b-q4"
    embed: Any = 1024
    search_answer: Any = 3
    asked: list[str] = field(default_factory=list)
    closed: bool = False

    def _give(self, name: str, value: Any) -> Any:
        self.asked.append(name)
        if isinstance(value, Exception):
            raise value
        return value

    async def models(self) -> Any:
        return self._give("models", self.models_answer)

    async def props_context(self) -> int | None:
        return self._give("props", self.props)  # type: ignore[no-any-return]

    async def ollama_context(self, model: str) -> int | None:
        return self._give("ollama", self.ollama)  # type: ignore[no-any-return]

    async def complete(self, model: str) -> str | None:
        return self._give("complete", self.completion)  # type: ignore[no-any-return]

    async def embed_size(self, model: str) -> int:
        return self._give("embed", self.embed)  # type: ignore[no-any-return]

    async def search(self) -> int:
        return self._give("search", self.search_answer)  # type: ignore[no-any-return]

    async def aclose(self) -> None:
        self.closed = True


def net(code: NetErrorCode, status: int | None = None) -> NetError:
    return NetError(code, "made up", status=status)


def make_tester(
    probe: FakeProbe, *, limit: HostTestLimit | None = None, opened: list[ModelHost] | None = None
) -> ModelHostTest:
    async def opener(h: ModelHost) -> FakeProbe:
        if opened is not None:
            opened.append(h)
        return probe

    return ModelHostTest(opener, clock=lambda: NOW, limit=limit)


def outcome(probe: FakeProbe, the_host: ModelHost | None = None, **kw: Any) -> HostTestReport:
    return run(make_tester(probe, **kw).run(the_host or host(), tenant_id=TENANT, source="owner"))


def log_lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    out = []
    for raw in capsys.readouterr().err.splitlines():
        try:
            line = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(line, dict) and str(line.get("event", "")).startswith("model_host"):
            out.append(line)
    return out


# ---------------------------------------------------------------- passing


def test_a_full_host_passes_every_step_and_says_so_without_paths_keys_or_answers(
    capsys: pytest.CaptureFixture[str],
) -> None:
    probe = FakeProbe()
    report = outcome(probe)
    assert report.passed
    assert report.written
    assert (report.verdict, report.stage, report.tested_at) == (PASSED, "done", NOW)
    assert report.models == ("qwen3:8b",)
    assert (report.context_tokens, report.context_from) == (16384, "props")
    assert (report.answered_model, report.embed_dims, report.search_results) == ("qwen3-8b-q4", 1024, 3)
    assert report.warnings == ()
    assert probe.asked == ["models", "props", "complete", "embed", "search"]
    assert probe.closed
    found = log_lines(capsys)
    assert [line["event"] for line in found] == ["model_host_test_started", "model_host_test_passed"]
    assert (found[0]["model"], found[0]["host"]) == ("office-gpu", "gpu.example.com")
    text = json.dumps(found)
    for canary in ("qwen3-8b-q4", FAKE_KEY, URL_PATH_CANARY, ANSWER_CANARY, "https://"):
        assert canary not in text


def test_vllms_length_is_used_when_props_is_not_there() -> None:
    probe = FakeProbe(
        props=net(NetErrorCode.CLIENT_ERROR, 404), models_answer=Listing(contexts={"qwen3:8b": 32768})
    )
    report = outcome(probe)
    assert (report.context_tokens, report.context_from, report.passed) == (32768, "models", True)
    assert "ollama" not in probe.asked


def test_ollamas_length_is_used_last_with_a_warning_about_its_window() -> None:
    probe = FakeProbe(props=None, ollama=40960)
    report = outcome(probe)
    assert (report.context_tokens, report.context_from) == (40960, "ollama")
    assert report.warnings == (WARN_OLLAMA_WINDOW,)


def test_a_context_nobody_says_is_not_measured_and_still_passes() -> None:
    probe = FakeProbe(props=net(NetErrorCode.TIMEOUT), ollama=net(NetErrorCode.CLIENT_ERROR, 404))
    report = outcome(probe)
    assert report.passed
    assert (report.context_tokens, report.warnings) == (None, (WARN_CONTEXT_NOT_MEASURED,))


@pytest.mark.parametrize(
    "failure",
    [net(NetErrorCode.CLIENT_ERROR, 404), net(NetErrorCode.AUTH, 403), net(NetErrorCode.BAD_RESPONSE, 200)],
)
def test_a_models_list_the_tunnel_does_not_show_is_a_warning_not_a_failure(failure: NetError) -> None:
    report = outcome(FakeProbe(models_answer=failure))
    assert report.passed
    assert report.models == ()
    assert WARN_MODELS_NOT_LISTED in report.warnings


def test_a_context_under_16k_is_warned() -> None:
    report = outcome(FakeProbe(props=12000))
    assert report.passed
    assert report.warnings == (WARN_CONTEXT_SMALL,)


def test_a_search_engine_is_only_searched() -> None:
    probe = FakeProbe()
    report = outcome(
        probe, host(kind="searxng", uses=frozenset({"search"}), upstream_model="-", key_ref=None)
    )
    assert report.passed
    assert probe.asked == ["search"]
    assert report.search_results == 3


def test_a_meaning_only_host_is_not_asked_to_chat_nor_held_to_the_context_minimum() -> None:
    probe = FakeProbe(props=2048)
    report = outcome(probe, host(uses=frozenset({"embed"})))
    assert report.passed
    assert probe.asked == ["models", "props", "embed"]


# ---------------------------------------------------------------- refusals


def test_a_small_context_is_refused_before_the_completion(capsys: pytest.CaptureFixture[str]) -> None:
    probe = FakeProbe(props=4096)
    report = outcome(probe)
    assert (report.verdict, report.stage, report.context_tokens) == (REFUSED_SMALL_CONTEXT, "context", 4096)
    assert report.written
    assert "complete" not in probe.asked
    (_, refused) = log_lines(capsys)
    assert refused["event"] == "model_host_test_refused"
    assert (refused["reason"], refused["stage"]) == (REFUSED_SMALL_CONTEXT, "context")


def test_a_meaning_over_2000_numbers_is_refused() -> None:
    report = outcome(FakeProbe(embed=3072))
    assert (report.verdict, report.stage, report.embed_dims) == (REFUSED_EMBED_SIZE, "embed", None)


@pytest.mark.parametrize(
    ("failure", "verdict"),
    [
        (net(NetErrorCode.AUTH, 401), REFUSED_AUTH),
        (net(NetErrorCode.CLIENT_ERROR, 500), REFUSED_UNAVAILABLE),
        (net(NetErrorCode.CLIENT_ERROR, 429), REFUSED_UNAVAILABLE),
        (net(NetErrorCode.CLIENT_ERROR, 400), REFUSED_STATUS),
        (net(NetErrorCode.BAD_RESPONSE, 200), REFUSED_BAD_ANSWER),
        (net(NetErrorCode.TOO_LARGE, 200), REFUSED_BAD_ANSWER),
        (net(NetErrorCode.TIMEOUT), REFUSED_UNAVAILABLE),
        (net(NetErrorCode.BLOCKED, 307), REFUSED_REDIRECT),
        (net(NetErrorCode.BLOCKED), REFUSED_ADDRESS),
    ],
)
def test_a_failed_completion_is_its_refusal(
    failure: NetError, verdict: str, capsys: pytest.CaptureFixture[str]
) -> None:
    report = outcome(FakeProbe(completion=failure))
    assert (report.verdict, report.stage, report.code, report.status) == (
        verdict,
        "completion",
        failure.detail_code,
        failure.status,
    )
    assert report.written is (verdict != REFUSED_UNAVAILABLE)
    refused = log_lines(capsys)[-1]
    assert (refused["code"], refused["http_status"]) == (failure.detail_code, failure.status)
    assert "made up" not in json.dumps(refused)  # our own wording only, never the error's text


def test_failed_meaning_and_search_steps_keep_what_was_found_before() -> None:
    embed = outcome(FakeProbe(embed=net(NetErrorCode.CLIENT_ERROR, 404)))
    assert (embed.verdict, embed.stage, embed.context_tokens) == (REFUSED_STATUS, "embed", 16384)
    search = outcome(FakeProbe(search_answer=net(NetErrorCode.BAD_RESPONSE, 200)))
    assert (search.verdict, search.stage, search.embed_dims) == (REFUSED_BAD_ANSWER, "search", 1024)


@pytest.mark.parametrize(
    ("failure", "verdict"),
    [
        (net(NetErrorCode.TIMEOUT), REFUSED_UNAVAILABLE),
        (net(NetErrorCode.UNAVAILABLE), REFUSED_UNAVAILABLE),
        (net(NetErrorCode.BLOCKED, 301), REFUSED_REDIRECT),
        (net(NetErrorCode.BLOCKED), REFUSED_ADDRESS),
    ],
)
def test_a_models_list_that_cannot_be_reached_ends_the_test(failure: NetError, verdict: str) -> None:
    probe = FakeProbe(models_answer=failure)
    report = outcome(probe)
    assert (report.verdict, report.stage) == (verdict, "models")
    assert probe.asked == ["models"]
    assert probe.closed


@pytest.mark.parametrize("where", ["props", "ollama"])
def test_a_host_that_moves_during_the_context_probes_is_refused(where: str) -> None:
    moved = net(NetErrorCode.BLOCKED)
    probe = FakeProbe(props=moved) if where == "props" else FakeProbe(props=None, ollama=moved)
    report = outcome(probe)
    assert (report.verdict, report.stage) == (REFUSED_ADDRESS, "context")


def test_an_address_the_rules_refuse_sends_nothing() -> None:
    async def opener(h: ModelHost) -> FakeProbe:
        raise NetError(NetErrorCode.BLOCKED, "plain http to a public address")

    report = run(ModelHostTest(opener, clock=lambda: NOW).run(host(), tenant_id=TENANT, source="command"))
    assert (report.verdict, report.stage, report.code) == (REFUSED_ADDRESS, "address", "net.blocked")


def test_a_cloud_door_is_not_tested_here() -> None:
    opened: list[ModelHost] = []
    report = outcome(
        FakeProbe(), host(kind="anthropic", trust="cloud", uses=frozenset({"chat"})), opened=opened
    )
    assert (report.verdict, report.written) == (REFUSED_KIND, False)
    assert opened == []


# ---------------------------------------------------------------- drift


def test_a_different_answering_model_is_warned_and_logged(capsys: pytest.CaptureFixture[str]) -> None:
    report = outcome(FakeProbe(completion="other-model"), host(answered_model="qwen3-8b-q4"))
    assert report.passed
    assert WARN_DRIFTED in report.warnings
    events = [line["event"] for line in log_lines(capsys)]
    assert "model_host_test_drifted" in events
    assert "other-model" not in json.dumps(log_lines(capsys))


@pytest.mark.parametrize(
    ("before", "now"), [("qwen3-8b-q4", "qwen3-8b-q4"), ("qwen3-8b-q4", None), (None, "x")]
)
def test_no_drift_without_a_change_both_sides_can_see(before: str | None, now: str | None) -> None:
    report = outcome(FakeProbe(completion=now), host(answered_model=before))
    assert WARN_DRIFTED not in report.warnings


# ---------------------------------------------------------------- the limit


def test_five_owner_tests_per_ten_minutes_then_refused_but_the_daily_retest_is_not_counted() -> None:
    limit = HostTestLimit()
    probe = FakeProbe()
    test = make_tester(probe, limit=limit)
    for _ in range(5):
        assert run(test.run(host(), tenant_id=TENANT, source="owner")).passed
    limited = run(test.run(host(), tenant_id=TENANT, source="command"))
    assert (limited.verdict, limited.stage, limited.code, limited.written) == (
        None,
        "limit",
        mt.RATE_LIMITED,
        False,
    )
    assert run(test.run(host(), tenant_id=TENANT, source="daily")).passed
    assert run(test.run(host(), tenant_id=uuid4(), source="owner")).passed  # another tenant has its own


def test_the_limit_window_moves_on() -> None:
    limit = HostTestLimit(most=1, window=timedelta(minutes=10))
    assert limit.take(TENANT, NOW)
    assert not limit.take(TENANT, NOW + timedelta(minutes=9))
    assert limit.take(TENANT, NOW + timedelta(minutes=10))


# ---------------------------------------------------------------- codes


def test_verdicts_for_other_errors() -> None:
    assert (
        verdict_for(SourceError(SourceErrorCode.UNAVAILABLE, "x", detail_code="net.server_error"))
        == REFUSED_UNAVAILABLE
    )
    assert (
        verdict_for(SourceError(SourceErrorCode.UNAVAILABLE, "x", detail_code="net.rate_limited"))
        == REFUSED_UNAVAILABLE
    )
    assert verdict_for(SourceError(SourceErrorCode.REFUSED, "x")) == REFUSED_BAD_ANSWER
    assert verdict_for(net(NetErrorCode.CLIENT_ERROR)) == REFUSED_STATUS


def test_every_verdict_fits_the_databases_check() -> None:
    shape = re.compile(r"^model_host\.[a-z_]{1,60}$")
    codes = [
        value
        for name, value in vars(mt).items()
        if name.startswith(("REFUSED_", "WARN_")) and isinstance(value, str)
    ]
    assert len(codes) >= 14
    assert all(shape.match(code) for code in [*codes, PASSED])


# ---------------------------------------------------------------- keeping the result, and the daily re-test


class FakeRows:
    """``ModelHostRows`` over a list, recording what each test wrote."""

    hosts_list: Sequence[ModelHostRow] = ()
    written: list[tuple[UUID, HostFindings]] = []  # noqa: RUF012  # reset per test

    def __init__(self, scope: object) -> None:
        pass

    async def hosts(self) -> list[ModelHostRow]:
        return list(self.hosts_list)

    async def record_test(self, host_id: UUID, found: HostFindings) -> bool:
        FakeRows.written.append((host_id, found))
        return True


class FakeDb:
    def scoped(self, tenant_id: UUID) -> object:
        return tenant_id


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> type[FakeRows]:
    FakeRows.written = []
    FakeRows.hosts_list = ()
    monkeypatch.setattr(mt, "ModelHostRows", FakeRows)
    return FakeRows


def test_a_passed_result_is_kept_with_the_answering_models_name(rows: type[FakeRows]) -> None:
    the_host = host()
    report = outcome(FakeProbe(), the_host)
    assert run(record_test(FakeDb(), TENANT, the_host, report))  # type: ignore[arg-type]  # a fake database
    ((host_id, found),) = rows.written
    assert host_id == the_host.host_id
    assert found == HostFindings(
        PASSED, NOW, context_tokens=16384, embed_dims=1024, answered_model="qwen3-8b-q4"
    )


def test_a_refusal_is_kept_but_keeps_the_last_answering_models_name(rows: type[FakeRows]) -> None:
    the_host = host(answered_model="before")
    report = outcome(FakeProbe(props=4096), the_host)
    assert run(record_test(FakeDb(), TENANT, the_host, report))  # type: ignore[arg-type]  # a fake database
    ((_, found),) = rows.written
    assert (found.verdict, found.answered_model, found.context_tokens) == (
        REFUSED_SMALL_CONTEXT,
        "before",
        4096,
    )


def test_an_outage_and_a_host_with_no_row_are_not_kept(rows: type[FakeRows]) -> None:
    outage = outcome(FakeProbe(completion=net(NetErrorCode.TIMEOUT)))
    assert not run(record_test(FakeDb(), TENANT, host(), outage))  # type: ignore[arg-type]  # a fake database
    passed = outcome(FakeProbe())
    assert not run(record_test(FakeDb(), TENANT, host(host_id=None), passed))  # type: ignore[arg-type]
    assert rows.written == []


def test_due_hosts() -> None:
    assert due(host(), NOW)
    assert not due(host(tested_at=NOW - timedelta(hours=1), verdict=PASSED), NOW)
    assert due(host(tested_at=NOW - timedelta(hours=23), verdict=PASSED), NOW)
    assert not due(host(kind="anthropic", trust="cloud"), NOW)  # its own protocol: never tested here
    assert due(host(kind="openai_cloud", trust="cloud"), NOW)  # the OpenAI door is tested (slice 6)


def _row(**over: Any) -> ModelHostRow:
    base = ModelHostRow(
        host_id=uuid4(),
        label="local-gemma",
        kind="openai_compatible",
        base_url="https://llm.example.com",
        upstream_model="local",
        uses=frozenset({"chat"}),
        trust="private",
        auth="none",
        changed_by="system:model-import",
        changed_at=NOW,
        created_at=NOW,
    )
    return replace(base, **over)


def test_the_daily_retest_tests_each_live_due_host_and_keeps_the_results(rows: type[FakeRows]) -> None:
    due_row = _row()
    rows.hosts_list = (
        due_row,
        _row(label="gone", removed_at=NOW),
        _row(label="fresh", verdict=PASSED, tested_at=NOW - timedelta(hours=2)),
    )
    probe = FakeProbe()
    count = run(retest_hosts(FakeDb(), TENANT, make_tester(probe), now=NOW))  # type: ignore[arg-type]  # a fake database
    assert count == 1
    ((host_id, found),) = rows.written
    assert (host_id, found.verdict) == (due_row.host_id, PASSED)
