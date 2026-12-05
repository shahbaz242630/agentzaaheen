"""Connecting GitHub (F21 slice 3): fine-grained tokens only, both probes judged right, the same Code card."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.live import build_card
from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.sdk import (
    KeyReason,
    ProbeAnswer,
    ProbeResult,
    ProbeVerdict,
    RepoHealth,
    judge_key,
)
from agentzaaheen.plugins.connectors.github import ALLOWED_HOSTS, BASE_URL
from agentzaaheen.plugins.connectors.github.connect import (
    CONNECTABLE,
    HEADERS,
    RECIPE,
    WRITE_PATHS,
    key_headers,
    repo_of,
    token_ends,
)
from tests.fixtures import connect_answers as answers
from tests.fixtures import github_world as world
from tools.dashboard_sources import GITHUB_SCHEDULE, github_card

# Built here from parts, never a real token.
TOKEN = "github_" + "pat_" + "1" * 22 + "_" + "Z" * 59
SETTINGS = {"repo": world.REPO}
SPEC = answers.connect_spec("github")


def probes(read: ProbeAnswer, write: ProbeAnswer) -> tuple[ProbeResult, ProbeResult, list[httpx.Request]]:
    return answers.through_probe_client(
        "github", CONNECTABLE, key_headers(SecretStr(TOKEN)), SETTINGS, read, write
    )


def test_the_manifest_names_this_connector_and_its_card() -> None:
    assert CONNECTABLE.source == "github"
    assert SPEC.cards == (RECIPE.card_id,)
    assert SPEC.reread == GITHUB_SCHEDULE == timedelta(hours=1)
    assert SPEC.expiry is not None
    assert (SPEC.expiry.kind, SPEC.expiry.header) == ("header", "github-authentication-token-expiration")
    assert [setting.name for setting in SPEC.settings] == ["repo"]


def test_only_a_fine_grained_token_has_the_right_shape() -> None:
    assert SPEC.key_matches(TOKEN)
    assert not SPEC.key_matches("ghp" + "_" + "Z" * 36)  # classic: broad scopes
    assert not SPEC.key_matches("gho" + "_" + "Z" * 36)
    assert not SPEC.key_matches("github_" + "pat_" + "short")
    assert not SPEC.key_matches(TOKEN + " ")


def test_the_repository_setting_must_be_owner_slash_name() -> None:
    assert SPEC.setting_problem("repo", world.REPO) is None
    assert SPEC.setting_problem("repo", "just-a-name") is not None
    assert SPEC.setting_problem("repo", "https://github.com/acme/widget") is not None
    with pytest.raises(ValueError, match="owner/name"):
        repo_of({})


def test_a_read_only_token_passes_both_probes_and_its_end_date_is_kept() -> None:
    read, write, seen = probes(answers.GITHUB_READ_OK, answers.GITHUB_WRITE_REFUSED)
    assert read.verdict is ProbeVerdict.PASSED
    assert read.key_expires_at == datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
    assert write.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    assert write.code is None  # GitHub's sentence never travels on
    assert judge_key(read, write).accepted
    get, *posts = seen
    assert (get.method, get.url.host, get.url.path) == ("GET", "api.github.com", "/user/repos")
    # On the chosen repository, filled from its checked setting: every area a token could write, in order.
    assert [(p.method, p.url.path, p.content) for p in posts] == [
        ("POST", path.replace("{repo}", world.REPO), b"{}") for path in WRITE_PATHS
    ]
    assert all(p.headers["Authorization"] == f"Bearer {TOKEN}" for p in posts)


def test_the_write_routes_are_this_connections_repository_only() -> None:
    assert SPEC.write_routes == tuple(f"POST {path}" for path in WRITE_PATHS)
    assert len(WRITE_PATHS) == 10
    assert SPEC.write_routes[0] == "POST /repos/{repo}/git/blobs"
    routes = SPEC.probe_routes(SETTINGS)
    assert routes[:2] == ("GET /user/repos", f"POST /repos/{world.REPO}/git/blobs")
    assert all(route.startswith(f"POST /repos/{world.REPO}/") for route in routes[1:])
    assert not any(word in route for route in routes for word in ("/issues", "/releases", "/git/refs"))
    for bad in ("acme/widget/../../admin", "acme/..", "-acme/widget"):
        with pytest.raises(ValueError, match="'repo'"):
            SPEC.probe_routes({"repo": bad})


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2027-03-01 12:00:00 UTC", datetime(2027, 3, 1, 12, 0, tzinfo=UTC)),
        ("2027-03-01 16:00:00 +0400", datetime(2027, 3, 1, 12, 0, tzinfo=UTC)),
        (None, None),  # no header: the token never ends
        ("next tuesday", None),
        ("2027-13-01 12:00:00 UTC", None),
    ],
)
def test_the_end_date_is_read_from_githubs_header(value: str | None, expected: datetime | None) -> None:
    assert token_ends(value) == expected


def test_a_token_that_may_write_contents_is_refused() -> None:
    read, write, _ = probes(answers.GITHUB_READ_OK, answers.GITHUB_WRITE_VALIDATED)
    assert write.verdict is ProbeVerdict.KEY_CAN_WRITE
    verdict = judge_key(read, write)
    assert (verdict.accepted, verdict.reason, verdict.alarm) == (False, KeyReason.KEY_CAN_WRITE, False)


def test_a_write_that_went_through_rings_the_alarm() -> None:
    read, write, _ = probes(answers.GITHUB_READ_OK, answers.GITHUB_WRITE_CREATED)
    verdict = judge_key(read, write)
    assert (verdict.reason, verdict.alarm) == (KeyReason.WRITE_WENT_THROUGH, True)


def test_a_token_that_cannot_see_the_repository_proves_nothing() -> None:
    read, write, _ = probes(answers.GITHUB_READ_OK, answers.GITHUB_WRITE_NO_REPO)
    assert judge_key(read, write).reason is KeyReason.WRITE_UNEXPECTED


def test_a_bad_token_is_refused_at_the_read() -> None:
    read, write, _ = probes(answers.GITHUB_READ_BAD_KEY, answers.GITHUB_WRITE_REFUSED)
    assert judge_key(read, write).reason is KeyReason.READ_REFUSED


def test_the_reader_and_card_give_the_card_the_dashboard_shows_today() -> None:
    async def read() -> RepoHealth:
        async with JsonClient(
            BASE_URL,
            policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
            headers=HEADERS,
            secret_headers=key_headers(SecretStr(TOKEN)),
            transport=httpx.MockTransport(world.GitHubWorld().serve),
        ) as http:
            batch = await CONNECTABLE.reader(http, SETTINGS, world.NOW)
        assert isinstance(batch, RepoHealth)
        return batch

    batch = asyncio.run(read())
    assert batch == world.EXPECTED
    later = world.NOW + timedelta(minutes=20)
    live = build_card(CONNECTABLE.card(batch), batch, read_at=world.NOW, schedule=SPEC.reread, now=later)
    assert live == github_card(batch, lambda: later)()
    assert live.id == "github"


def test_the_card_takes_a_repositorys_health_only() -> None:
    with pytest.raises(TypeError):
        CONNECTABLE.card(answers.GITHUB_READ_OK)  # type: ignore[arg-type]  # the wrong kind on purpose
