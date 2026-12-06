"""When a model host may be trusted, and the pure rules of Customize → Models (ADR-046 slice 4).

- The known-cloud list is compared label by label: a listed name or any name under it; a suffix only
  for the names under it; Bedrock by its shape. Never a substring.
- A folder's approval ties to one stored, private host: its id and its address's hash.
- The Test's probe is strict for a known cloud, a customer's own machine's rules for anything else.
- What the Add form gives is cleaned and checked before anything is tested or saved; its fingerprint
  and passkey purposes name exactly those values; a host's own vault slots are named by its id.

No network and no database.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import HostDraft, HostSecrets, HostVerdict, ModelHost
from agentzaaheen.core.policy.model_host_control import (
    SEARXNG_MODEL,
    add_purpose,
    assign_purpose,
    clean_base_url,
    draft_host,
    fingerprint,
    key_problem,
    normalized,
    slot_connector,
    slot_of,
    slot_ref,
    summary,
    warnings_of,
)
from agentzaaheen.core.policy.model_routes import PASSED
from agentzaaheen.core.policy.model_test import WARN_CONTEXT_NOT_MEASURED, WARN_CONTEXT_SMALL
from agentzaaheen.core.policy.model_trust import (
    ATTESTATION,
    host_is_known_cloud,
    is_known_cloud,
    probe_trust,
    tie_of,
    tied,
    trust_purpose,
    url_hash,
)
from agentzaaheen.core.store import HostTie, ModelHostRow

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
HOST_ID = UUID("00000000-0000-4000-8000-00000000a001")
FAKE_KEY = "fake-key-" + "d4" * 10  # built here, never a real key
FAKE_ID = "2" * 32 + ".access"
FAKE_SECRET = "9" * 64


@pytest.mark.parametrize(
    "host",
    [
        "api.openai.com",
        "API.OpenAI.com.",
        "eu.api.openai.com",
        "api.anthropic.com",
        "generativelanguage.googleapis.com",
        "openrouter.ai",
        "api.groq.com",
        "api.together.xyz",
        "api.mistral.ai",
        "api.deepseek.com",
        "api.fireworks.ai",
        "api.x.ai",
        "api.cerebras.ai",
        "my-team.openai.azure.com",
        "endpoint-1.us-east-1.huggingface.cloud",
        "bedrock-runtime.eu-west-1.amazonaws.com",
        "bedrock-runtime-fips.us-east-1.amazonaws.com",
    ],
)
def test_public_model_apis_are_known_clouds(host: str) -> None:
    assert is_known_cloud(host)


@pytest.mark.parametrize(
    "host",
    [
        "",
        "ollama",
        "gpu.example.com",
        "openai.com",  # not the API's own name
        "notapi.openai.com.example.net",  # the listed name only as a prefix, never a substring match
        "evilapi.openai.com",  # a different label, not a name under api.openai.com
        "openai.azure.com",  # the suffix itself is not a customer's endpoint
        "huggingface.cloud",
        "bedrock-runtime.amazonaws.com",  # too short: no region
        "bedrock.eu-west-1.amazonaws.com",
        "api..openai.com",  # an empty label
    ],
)
def test_other_names_are_not_known_clouds(host: str) -> None:
    assert not is_known_cloud(host)


def _host(base: str = "http://ollama:11434", **over: object) -> ModelHost:
    host = ModelHost("office-gpu", "openai_compatible", base, "qwen3:8b", "private", frozenset({"chat"}))
    return replace(host, host_id=HOST_ID, **over)  # type: ignore[arg-type]  # a test's stand-in


def test_a_cloud_door_or_a_listed_name_is_never_trusted_and_its_probe_is_strict() -> None:
    assert host_is_known_cloud(_host(kind="anthropic"))
    assert host_is_known_cloud(_host("https://api.openai.com"))
    assert probe_trust(_host("https://api.openai.com")) == "cloud"
    assert not host_is_known_cloud(_host())
    assert probe_trust(_host()) == "private"  # a customer's own machine, whatever the row's data trust
    assert probe_trust(_host(trust="cloud")) == "private"


def test_the_trust_purpose_binds_the_id_the_address_hash_and_the_model() -> None:
    purpose = trust_purpose(HOST_ID, "https://gpu.example.com", "qwen3:8b")
    assert purpose.startswith(f"step:model-host-trust:{HOST_ID}:{url_hash('https://gpu.example.com')}:")
    assert "qwen3" not in purpose  # the model's name only as a hash
    assert purpose != trust_purpose(HOST_ID, "https://gpu.example.com", "qwen3:14b")
    assert purpose != trust_purpose(uuid4(), "https://gpu.example.com", "qwen3:8b")
    assert len(url_hash("x")) == 64
    assert "customer data may be sent" in ATTESTATION


def test_a_folder_approval_ties_to_one_stored_private_host() -> None:
    host = _host()
    tie = tie_of(host)
    assert tie == HostTie(HOST_ID, url_hash("http://ollama:11434"))
    assert tied(tie, host)
    assert not tied(tie, replace(host, host_id=uuid4()))  # a replaced host is a new id
    assert not tied(tie, replace(host, base_url="http://ollama:11435"))
    assert not tied(tie, replace(host, trust="cloud"))
    assert not tied(tie, None)
    assert not tied(None, host)
    assert tie_of(replace(host, host_id=None)) is None  # --model-url with no rows: nothing to tie to


# ---------------------------------------------------------------- the Add form's values


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("https://GPU.example.com", "https://gpu.example.com"),
        ("https://gpu.example.com:443/", "https://gpu.example.com"),
        ("https://gpu.example.com:8443", "https://gpu.example.com:8443"),
        ("http://ollama:11434", "http://ollama:11434"),
        ("http://192.168.1.20:80", "http://192.168.1.20"),
        ("http://[fd00::5]:8080", "http://[fd00::5]:8080"),
        (" http://ollama:11434 ", "http://ollama:11434"),
        ("ftp://gpu.example.com", None),
        ("https://user:pw@gpu.example.com", None),
        ("https://gpu.example.com/v1", None),
        ("https://gpu.example.com?x=1", None),
        ("https://gpu.example.com#x", None),
        ("https://gpu.example.com:notaport", None),
        ("https://", None),
        ("https://gpu_box.example.com", None),  # the stored shape allows no underscore
        ("https://" + "a" * 300 + ".com", None),
    ],
)
def test_an_address_is_kept_as_scheme_host_and_port(raw: str, clean: str | None) -> None:
    assert clean_base_url(raw) == clean


def test_a_key_is_printable_ascii_of_a_sensible_length() -> None:
    assert key_problem(FAKE_KEY) is None
    assert key_problem("short") is not None
    assert key_problem("x" * 513) is not None
    assert key_problem("has a space in it") is not None
    assert key_problem("bad\x07control") is not None


def _draft(**over: object) -> HostDraft:
    draft = HostDraft(
        label="office-gpu",
        kind="openai_compatible",
        base_url="https://GPU.example.com/",
        upstream_model=" qwen3:8b ",
        uses=frozenset({"chat", "embed"}),
        auth="bearer",
        secrets=HostSecrets(api_key=SecretStr(FAKE_KEY)),
    )
    return replace(draft, **over)  # type: ignore[arg-type]  # a test's stand-in


def test_a_good_draft_is_cleaned() -> None:
    cleaned = normalized(_draft())
    assert isinstance(cleaned, HostDraft)
    assert (cleaned.base_url, cleaned.upstream_model) == ("https://gpu.example.com", "qwen3:8b")
    search = normalized(_draft(kind="searxng", uses=frozenset({"search"}), upstream_model="", auth="none",
                               secrets=HostSecrets()))  # fmt: skip
    assert isinstance(search, HostDraft)
    assert search.upstream_model == SEARXNG_MODEL
    access = normalized(
        _draft(
            auth="bearer_access", secrets=HostSecrets(SecretStr(FAKE_KEY), FAKE_ID, SecretStr(FAKE_SECRET))
        )
    )
    assert isinstance(access, HostDraft)


@pytest.mark.parametrize(
    ("over", "verdict"),
    [
        ({"label": "Office GPU"}, HostVerdict.BAD_LABEL),
        ({"kind": "anthropic"}, HostVerdict.BAD_KIND),
        ({"base_url": "https://gpu.example.com/v1"}, HostVerdict.BAD_ADDRESS),
        ({"upstream_model": ""}, HostVerdict.BAD_MODEL),
        ({"upstream_model": "a\nb"}, HostVerdict.BAD_MODEL),
        ({"upstream_model": "m" * 201}, HostVerdict.BAD_MODEL),
        ({"uses": frozenset()}, HostVerdict.BAD_USES),
        ({"uses": frozenset({"chat", "dance"})}, HostVerdict.BAD_USES),
        ({"kind": "searxng", "uses": frozenset({"chat"})}, HostVerdict.BAD_USES),
        ({"auth": "basic"}, HostVerdict.BAD_AUTH),
        ({"auth": "none"}, HostVerdict.BAD_AUTH),  # a key with no auth
        ({"secrets": HostSecrets()}, HostVerdict.BAD_AUTH),  # bearer with no key
        ({"secrets": HostSecrets(api_key=SecretStr("short"))}, HostVerdict.BAD_KEY),
        (
            {"auth": "bearer_access", "secrets": HostSecrets(SecretStr(FAKE_KEY), FAKE_ID, None)},
            HostVerdict.BAD_AUTH,
        ),
        (
            {
                "auth": "bearer_access",
                "secrets": HostSecrets(SecretStr(FAKE_KEY), "no-suffix", SecretStr("x")),
            },
            HostVerdict.BAD_KEY,
        ),
        (
            {"secrets": HostSecrets(SecretStr(FAKE_KEY), FAKE_ID, SecretStr(FAKE_SECRET))},
            HostVerdict.BAD_AUTH,
        ),
    ],
)
def test_a_bad_draft_says_why_with_a_code(over: dict[str, object], verdict: HostVerdict) -> None:
    assert normalized(_draft(**over)) == verdict


def test_the_fingerprint_and_purposes_name_exactly_these_values() -> None:
    first = normalized(_draft())
    assert isinstance(first, HostDraft)
    other_key = normalized(_draft(secrets=HostSecrets(api_key=SecretStr(FAKE_KEY + "x"))))
    assert isinstance(other_key, HostDraft)
    assert fingerprint(first) != fingerprint(other_key)
    assert FAKE_KEY not in fingerprint(first)
    assert add_purpose(first).startswith("step:model-host-add:office-gpu:")
    assert FAKE_KEY not in add_purpose(first)
    assert add_purpose(first) != add_purpose(replace(first, upstream_model="qwen3:14b"))
    assert assign_purpose("level2", HOST_ID) == f"step:model-job:level2:{HOST_ID}"
    host = draft_host(first)
    assert (host.trust, host.host_id, host.key_ref, host.uses) == (
        "cloud",
        None,
        None,
        frozenset({"chat", "embed"}),
    )
    assert draft_host(replace(first, kind="searxng")).kind == "searxng"


def test_a_hosts_own_slots_are_named_by_its_id() -> None:
    assert slot_connector(HOST_ID) == f"model:{HOST_ID}"
    assert slot_of(slot_ref(HOST_ID, "api_key")) == (HOST_ID, "api_key")
    assert slot_of(slot_ref(HOST_ID, "access_token")) == (HOST_ID, "access_token")
    for ref in (None, "server_model/api_key", "model:office/api_key", f"model:{HOST_ID}/other",
                f"model:{str(HOST_ID).upper()}/api_key"):  # fmt: skip
        assert slot_of(ref) is None


def _row(**over: object) -> ModelHostRow:
    row = ModelHostRow(
        host_id=HOST_ID,
        label="office-gpu",
        kind="openai_compatible",
        base_url="http://ollama:11434",
        upstream_model="qwen3:8b",
        uses=frozenset({"chat"}),
        trust="private",
        auth="none",
        changed_by="user:0f0f0f0f-0000-4000-8000-000000000001",
        changed_at=NOW,
        created_at=NOW,
        verdict=PASSED,
        tested_at=NOW - timedelta(hours=1),
        context_tokens=32768,
        step_up_at=NOW,
    )
    return replace(row, **over)  # type: ignore[arg-type]  # a test's stand-in


def test_the_page_warns_about_a_small_or_unmeasured_context_only_after_a_pass() -> None:
    assert warnings_of(_row()) == ()
    assert warnings_of(_row(context_tokens=12000)) == (WARN_CONTEXT_SMALL,)
    assert warnings_of(_row(context_tokens=None)) == (WARN_CONTEXT_NOT_MEASURED,)
    assert warnings_of(_row(verdict="model_host.refused_auth", context_tokens=None)) == ()
    assert warnings_of(_row(uses=frozenset({"embed"}), context_tokens=None)) == ()


def test_a_summary_never_holds_an_address_or_a_slot_and_says_what_may_go_now() -> None:
    shown = summary(_row(key_ref=slot_ref(HOST_ID, "api_key"), auth="bearer"), {"level2": HOST_ID}, NOW)
    assert (shown.host, shown.jobs, shown.data_allowed, shown.known_cloud, shown.imported) == (
        "ollama",
        ("level2",),
        True,
        False,
        False,
    )
    assert "model:" not in repr(shown)
    stale = summary(_row(tested_at=NOW - timedelta(days=8)), {}, NOW)
    assert (stale.data_allowed, stale.jobs) == (False, ())
