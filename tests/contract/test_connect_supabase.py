"""Connecting Supabase (F21 slice 3): scoped tokens only, both probes judged right, the same Backend card."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.api.live import build_card
from agentzaaheen.core.sdk import (
    BackendHealth,
    KeyReason,
    ProbeAnswer,
    ProbeResult,
    ProbeVerdict,
    ProjectState,
    QuickState,
    judge_key,
)
from agentzaaheen.plugins.connectors.supabase import FakeSupabaseApi
from agentzaaheen.plugins.connectors.supabase.connect import (
    CONNECTABLE,
    RECIPE,
    WRITE_PATHS,
    key_headers,
    ref_of,
)
from tests.fixtures import connect_answers as answers
from tests.unit.test_supabase import NOW, REF, healthy_api
from tools.dashboard_supabase import SUPABASE_SCHEDULE, supabase_maker

# Built here from parts, never a real token.
TOKEN = "sbp_" + "fc" + "0" * 40
SETTINGS = {"ref": REF}
SPEC = answers.connect_spec("supabase")


def probes(read: ProbeAnswer, write: ProbeAnswer) -> tuple[ProbeResult, ProbeResult, list[httpx.Request]]:
    return answers.through_probe_client(
        "supabase", CONNECTABLE, key_headers(SecretStr(TOKEN)), SETTINGS, read, write
    )


def test_the_manifest_names_this_connector_and_its_card() -> None:
    assert CONNECTABLE.source == "supabase"
    assert SPEC.cards == (RECIPE.card_id,)
    assert SPEC.reread == SUPABASE_SCHEDULE == timedelta(minutes=5)
    assert SPEC.expiry_kind == "ask"
    assert [setting.name for setting in SPEC.settings] == ["ref", "unused"]
    assert SPEC.probe_routes(SETTINGS) == (
        f"GET /v1/projects/{REF}",
        *(f"POST {path.replace('{ref}', REF)}" for path in WRITE_PATHS),
    )
    assert SPEC.write_routes == tuple(f"POST {path}" for path in WRITE_PATHS)
    assert (len(WRITE_PATHS), WRITE_PATHS[0]) == (8, "/v1/projects")


def test_only_a_scoped_token_has_the_right_shape() -> None:
    assert SPEC.key_matches(TOKEN)
    assert not SPEC.key_matches("sbp_" + "a" * 40)  # unscoped: everything the account can do
    assert not SPEC.key_matches("sb_" + "secret_" + "a" * 30)  # a project's secret key, not an access token
    assert not SPEC.key_matches(TOKEN + "\t")


def test_the_project_ref_setting_is_checked() -> None:
    assert SPEC.setting_problem("ref", REF) is None
    assert SPEC.setting_problem("ref", "https://abcdefghijklmnopqrst.supabase.co") is not None
    with pytest.raises(ValueError, match="ref"):
        ref_of({})


def test_a_read_only_token_passes_both_probes_through_the_core_client() -> None:
    read, write, seen = probes(answers.SUPABASE_READ_OK, answers.SUPABASE_WRITE_REFUSED)
    assert read.verdict is ProbeVerdict.PASSED
    assert write.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    assert judge_key(read, write).accepted
    get, *posts = seen
    assert (get.method, get.url.host, get.url.path) == ("GET", "api.supabase.com", f"/v1/projects/{REF}")
    assert [(p.method, p.url.host, p.url.path, p.content) for p in posts] == [
        ("POST", "api.supabase.com", path.replace("{ref}", REF), b"{}") for path in WRITE_PATHS
    ]
    assert all(p.headers["Authorization"] == f"Bearer {TOKEN}" for p in posts)


def test_a_token_that_may_create_projects_is_refused() -> None:
    read, write, _ = probes(answers.SUPABASE_READ_OK, answers.SUPABASE_WRITE_VALIDATED)
    assert write.verdict is ProbeVerdict.KEY_CAN_WRITE
    verdict = judge_key(read, write)
    assert (verdict.accepted, verdict.reason, verdict.alarm) == (False, KeyReason.KEY_CAN_WRITE, False)


def test_a_write_that_went_through_rings_the_alarm() -> None:
    read, write, _ = probes(answers.SUPABASE_READ_OK, answers.SUPABASE_WRITE_CREATED)
    verdict = judge_key(read, write)
    assert (verdict.reason, verdict.alarm) == (KeyReason.WRITE_WENT_THROUGH, True)


def test_a_payment_or_rate_answer_proves_nothing() -> None:
    for status in (402, 429):
        read, write, _ = probes(answers.SUPABASE_READ_OK, ProbeAnswer(status, {}))
        assert judge_key(read, write).reason is KeyReason.WRITE_UNEXPECTED


def test_a_bad_token_is_refused_at_the_read() -> None:
    read, write, _ = probes(answers.SUPABASE_READ_BAD_KEY, answers.SUPABASE_WRITE_REFUSED)
    assert judge_key(read, write).reason is KeyReason.READ_REFUSED


def test_the_reader_and_card_give_the_card_the_dashboard_shows_today() -> None:
    api = FakeSupabaseApi(healthy_api())
    batch = asyncio.run(CONNECTABLE.reader(api, SETTINGS, NOW))
    assert isinstance(batch, BackendHealth)
    assert batch.project_ref == REF
    later = NOW + timedelta(minutes=8)
    live = build_card(CONNECTABLE.card(batch), batch, read_at=NOW, schedule=SPEC.reread, now=later)
    assert live == supabase_maker(lambda: HeldRead(SPEC.reread, batch), lambda: later)()
    assert live.id == "supabase"


def test_its_state_alone_is_one_read_and_the_same_state() -> None:
    api = FakeSupabaseApi(healthy_api())
    assert isinstance(CONNECTABLE, QuickState)
    state = asyncio.run(CONNECTABLE.read_state(api, SETTINGS, NOW))
    assert (state.state, state.fetched_at) == (ProjectState.HEALTHY, NOW)
    assert api.asked == [(f"/v1/projects/{REF}", {})]


def test_services_switched_off_on_purpose_are_never_asked_about() -> None:
    assert SPEC.setting_problem("unused", "rest") is None
    assert SPEC.setting_problem("unused", "graphql") is not None  # not a service we know
    unhealthy_rest = healthy_api()
    unhealthy_rest[f"/v1/projects/{REF}/health"] = [
        {"name": name, "healthy": name != "rest", "status": "ACTIVE_HEALTHY"}
        for name in ("db", "auth", "rest", "storage", "realtime")
    ]
    api = FakeSupabaseApi(unhealthy_rest)
    batch = asyncio.run(CONNECTABLE.reader(api, {**SETTINGS, "unused": ("rest",)}, NOW))
    assert isinstance(batch, BackendHealth)
    assert [service.name for service in batch.services] == ["db", "auth", "storage", "realtime"]
    assert batch.healthy_services == len(batch.services)
    asked = [params.get("services") for path, params in api.asked if path.endswith("/health")]
    assert asked == ["db,auth,storage,realtime"]
    # Without the setting, the same project shows rest as unhealthy, as the dashboard does today.
    everything = asyncio.run(CONNECTABLE.reader(FakeSupabaseApi(unhealthy_rest), SETTINGS, NOW))
    assert isinstance(everything, BackendHealth)
    assert everything.healthy_services == len(everything.services) - 1


def test_the_card_takes_a_projects_health_only() -> None:
    with pytest.raises(TypeError):
        CONNECTABLE.card(answers.SUPABASE_READ_OK)  # type: ignore[arg-type]  # the wrong kind on purpose
