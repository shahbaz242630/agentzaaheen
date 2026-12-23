"""The one client that may write to GitHub (ADR-SEC-024): a closed list, one attempt, never over a file.

A pretend GitHub answers over a mock transport (``tests.fixtures.publish_world``); nothing reaches the real
one.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.github_publish import MUST_NOT_WRITE, ROUTES, WRITES, GitHubPublish
from agentzaaheen.core.registry.connectors import read_connect, read_connector
from agentzaaheen.core.sdk import ToolLevel
from agentzaaheen.core.sdk.publish import Protection, RepoFacts, Step, Trace, branch_name
from tests.fixtures.publish_world import HEAD, KEY, REPO, GitHubWorld, answers, lost, unreachable

MANIFESTS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins" / "connectors"
BRANCH = branch_name(UUID("00000000-0000-4000-8000-0000000000e1"))
PATH = "content/blog/2026-12-23-tips.md"


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


# ---- the closed list


def test_the_manifest_lists_exactly_the_clients_calls_and_none_merges_updates_or_deletes() -> None:
    manifest = read_connector(MANIFESTS / "github-publish")
    assert frozenset(manifest.endpoints) == ROUTES
    assert (manifest.level, manifest.hosts) == (ToolLevel.ACT, ("api.github.com",))
    assert read_connect(MANIFESTS / "github-publish") is None  # never offered by the read-only Connect wizard
    methods = {route.partition(" ")[0] for route in ROUTES}
    assert methods == {"GET", "POST", "PUT"}
    assert not any(
        word in route for route in ROUTES for word in ("merge", "/git/refs/", "workflows", "dispatch")
    )
    assert {r.partition(" ")[0] for r in WRITES} == {"POST", "PUT"}


def test_the_reader_stays_read_only_with_its_own_list() -> None:
    reader = read_connector(MANIFESTS / "github")
    assert reader.level is ToolLevel.READ
    assert all(e.startswith("GET ") for e in reader.endpoints)


@pytest.mark.parametrize(
    "endpoints", [ROUTES | {"PUT /repos/{owner}/{repo}/pulls/{n}/merge"}, ROUTES - {WRITES[0]}, []]
)
def test_a_list_that_is_not_exactly_the_clients_stops_it(endpoints: set[str]) -> None:
    with pytest.raises(ValueError, match="exactly"):
        GitHubPublish(GitHubWorld().http(), endpoints=endpoints)


@pytest.mark.parametrize("repo", ["corner-shop", "a/b/c", "../x", "corner-shop/..", "corner shop/x", ""])
def test_an_odd_repository_is_never_asked(repo: str) -> None:
    world = GitHubWorld()
    with pytest.raises(NetError) as caught:
        run(world.client().look(KEY, repo))
    assert (caught.value.net_code, world.seen) == (NetErrorCode.BLOCKED, [])


def test_a_call_that_is_not_on_the_list_never_leaves() -> None:
    world = GitHubWorld()
    with pytest.raises(NetError):
        run(world.client()._call("DELETE /repos/{owner}/{repo}", KEY, REPO))
    assert world.seen == []


# ---- reading


def test_looking_gives_the_repository_as_github_spells_it() -> None:
    world = GitHubWorld(private=False, full_name="Corner-Shop/Website", base="release/1.0")
    world.branches = {"release/1.0": {}}
    facts = run(world.client().look(KEY, REPO))
    assert facts == RepoFacts(
        "Corner-Shop/Website", True, "release/1.0", HEAD, datetime(2027, 3, 1, tzinfo=UTC)
    )
    sent = world.headers[0]
    assert sent["Authorization"] == f"Bearer {KEY.get_secret_value()}"
    assert (sent["Accept"], sent["X-GitHub-Api-Version"]) == ("application/vnd.github+json", "2022-11-28")
    assert sent["User-Agent"]


@pytest.mark.parametrize(
    ("world", "code"),
    [
        (GitHubWorld(instead={"GET": answers(401)}), "publisher.key_refused"),
        (GitHubWorld(instead={"GET": answers(404)}), "publisher.repo_not_found"),
        (GitHubWorld(instead={"GET": answers(500)}), "publisher.no_clear_answer"),
        (GitHubWorld(instead={"GET": answers(301)}), "publisher.repo_moved"),
        (GitHubWorld(full_name="corner-shop/other"), "publisher.repo_moved"),
        (GitHubWorld(archived=True), "publisher.repo_archived"),
        (GitHubWorld(base="odd branch"), "publisher.odd_branch"),
        (GitHubWorld(instead={"GET branches": answers(403)}), "publisher.needs_contents"),
        (GitHubWorld(instead={"GET branches": answers(404)}), "publisher.empty_repo"),
        (
            GitHubWorld(instead={"GET branches": answers(200, {"commit": {"sha": "x"}})}),
            "publisher.no_clear_answer",
        ),
        (GitHubWorld(instead={"GET branches": answers(200, {})}), "publisher.no_clear_answer"),
    ],
)
def test_a_repository_that_cannot_be_used_says_why(world: GitHubWorld, code: str) -> None:
    assert run(world.client().look(KEY, REPO)) == code


def test_an_unreachable_github_is_an_error_not_an_answer() -> None:
    with pytest.raises(NetError):
        run(GitHubWorld(instead={"GET": unreachable}).client().look(KEY, REPO))


@pytest.mark.parametrize("value", ["", "soon", "2027-13-01 00:00:00 UTC"])
def test_a_key_without_a_readable_end_date_has_none(value: str) -> None:
    from agentzaaheen.core.net.github_publish import _ends  # noqa: PLC0415

    assert _ends(value) is None


@pytest.mark.parametrize(
    ("world", "said"),
    [
        (GitHubWorld(rules=[{"type": "deletion"}, {"type": "pull_request"}]), Protection.PULL_REQUEST),
        (GitHubWorld(protected=True), Protection.SOME_RULES),
        (GitHubWorld(protected=True, rules=None), Protection.SOME_RULES),
        (GitHubWorld(rules=[{"type": "deletion"}, "odd"]), Protection.SOME_RULES),  # type: ignore[list-item]
        (GitHubWorld(), Protection.NONE),
        (GitHubWorld(rules=None), Protection.UNKNOWN),
        (GitHubWorld(instead={"GET branches": answers(403)}), Protection.UNKNOWN),
        (GitHubWorld(instead={"GET rules": lost}), Protection.UNKNOWN),
        (GitHubWorld(instead={"GET rules": answers(200, {"odd": 1})}), Protection.UNKNOWN),
    ],
)
def test_protection_is_said_only_as_far_as_github_showed_it(world: GitHubWorld, said: Protection) -> None:
    assert run(world.client().protection(KEY, REPO, "main")) is said


def test_whether_a_file_is_there_already() -> None:
    world = GitHubWorld()
    client = world.client()
    assert run(client.taken(KEY, REPO, PATH, HEAD)) is False
    world.branches["main"][PATH] = b"x"
    assert run(client.taken(KEY, REPO, PATH, HEAD)) is True
    world.instead["GET contents"] = lambda: httpx.Response(200, content=b"[" + b"1," * 400_000 + b"1]")
    assert run(client.taken(KEY, REPO, PATH, HEAD)) is True  # too big to read is still there
    world.instead["GET contents"] = answers(500)
    assert run(client.taken(KEY, REPO, PATH, HEAD)) is None
    world.instead["GET contents"] = lost
    with pytest.raises(NetError):
        run(client.taken(KEY, REPO, PATH, HEAD))


# ---- the key's proof


def test_a_right_key_is_proven_with_empty_bodies_only() -> None:
    world = GitHubWorld()
    assert run(world.client().prove(KEY, REPO)) is None
    assert [body for _, _, body in world.seen] == [{}] * 5
    assert world.wrote() == []
    assert list(world.branches) == ["main"]


@pytest.mark.parametrize(
    ("writes", "code"),
    [
        (frozenset({"pulls"}), "publisher.needs_contents"),
        (frozenset({"git/blobs"}), "publisher.needs_pull_requests"),
        (frozenset({"git/blobs", "pulls", "deployments"}), "publisher.key_too_wide"),
        (frozenset({"git/blobs", "pulls", "actions/variables"}), "publisher.key_too_wide"),
        (frozenset({"git/blobs", "pulls", "keys"}), "publisher.key_too_wide"),
    ],
)
def test_a_key_that_can_do_less_or_more_is_refused(writes: frozenset[str], code: str) -> None:
    assert run(GitHubWorld(writes=writes).client().prove(KEY, REPO)) == code


@pytest.mark.parametrize(
    ("where", "status", "code"),
    [
        ("POST git/blobs", 201, "publisher.no_clear_answer"),
        ("POST git/blobs", 500, "publisher.no_clear_answer"),
        ("POST keys", 201, "publisher.key_too_wide"),
        ("POST keys", 429, "publisher.no_clear_answer"),
    ],
)
def test_an_answer_that_proves_nothing_is_not_taken_as_proof(where: str, status: int, code: str) -> None:
    world = GitHubWorld(instead={where: answers(status)})
    assert run(world.client().prove(KEY, REPO)) == code
    assert len(MUST_NOT_WRITE) == 3


# ---- the three writes


def _publish(world: GitHubWorld) -> tuple[Step, Step, Step]:
    client = world.client()

    async def all_three() -> tuple[Step, Step, Step]:
        return (
            await client.make_branch(KEY, REPO, BRANCH, HEAD),
            await client.add_file(KEY, REPO, BRANCH, PATH, "caf\u00e9\n".encode(), "Add it"),
            await client.open_pull(KEY, REPO, BRANCH, "main", "Publish it", "Words"),
        )

    return run(all_three())


def test_a_branch_a_file_and_a_pull_request_are_made_once_each() -> None:
    world = GitHubWorld()
    assert _publish(world) == (Step("done", 201), Step("done", 201), Step("done", 201, 7))
    assert world.wrote() == ["POST git/refs", f"PUT contents/{PATH}", "POST pulls"]
    assert world.branches[BRANCH][PATH] == "caf\u00e9\n".encode()
    assert PATH not in world.branches["main"]
    assert "sha" not in (world.seen[1][2] or {})  # so GitHub never lets it replace a file


def test_github_refuses_a_path_that_is_taken_and_a_branch_that_exists() -> None:
    world = GitHubWorld()
    world.branches["main"][PATH] = b"theirs"
    assert _publish(world)[1] == Step("refused", 422)
    assert world.branches[BRANCH][PATH] == b"theirs"
    assert run(world.client().make_branch(KEY, REPO, BRANCH, HEAD)) == Step("refused", 422)


@pytest.mark.parametrize(
    ("how", "step"),
    [
        (lost, Step("unknown")),
        (unreachable, Step("refused")),
        (answers(500), Step("unknown", 500)),
        (answers(200), Step("unknown", 200)),
        (answers(307), Step("unknown", 307)),
        (answers(403), Step("refused", 403)),
        (answers(429), Step("refused", 429)),
    ],
)
def test_a_write_is_done_refused_or_not_known_and_asked_once(how: Any, step: Step) -> None:
    world = GitHubWorld(instead={"POST git/refs": how})
    assert run(world.client().make_branch(KEY, REPO, BRANCH, HEAD)) == step
    assert len(world.seen) == 1


@pytest.mark.parametrize("number", [None, 0, -1, "7", True])
def test_a_pull_request_without_its_number_is_not_known(number: object) -> None:
    world = GitHubWorld(instead={"POST pulls": answers(201, {"number": number})})
    assert run(world.client().open_pull(KEY, REPO, BRANCH, "main", "t", "b")) == Step("unknown", 201)


def test_only_our_own_branch_one_plain_file_and_a_full_commit_are_ever_written() -> None:
    world = GitHubWorld()
    client = world.client()
    calls = [
        client.make_branch(KEY, REPO, "main", HEAD),
        client.make_branch(KEY, REPO, BRANCH + "/x", HEAD),
        client.make_branch(KEY, REPO, BRANCH, "main"),
        client.add_file(KEY, REPO, "main", PATH, b"x", "m"),
        client.add_file(KEY, REPO, BRANCH, ".github/workflows/x.md", b"x", "m"),
        client.add_file(KEY, REPO, BRANCH, "a/../b.md", b"x", "m"),
        client.add_file(KEY, REPO, BRANCH, "content/x.yml", b"x", "m"),
        client.open_pull(KEY, REPO, "main", "main", "t", "b"),
    ]
    for call in calls:
        with pytest.raises(NetError):
            run(call)
    assert world.seen == []


# ---- settling


def test_our_branch_and_pull_request_are_found_by_our_own_name_only() -> None:
    world = GitHubWorld()
    client = world.client()
    assert run(client.trace(KEY, REPO, BRANCH)) == Trace(False, None)
    world.branches[BRANCH] = {}
    assert run(client.trace(KEY, REPO, BRANCH)) == Trace(True, None)
    world.pulls = [
        world.pull(BRANCH, "main", 3, repo="stranger/website"),  # a fork's branch of the same name
        world.pull(BRANCH, "other", 4),  # ours, though a person changed what it merges into
        {"number": 5, "head": {"ref": BRANCH, "repo": None}, "base": {"ref": "main"}},
        {"number": "6", "head": {"ref": BRANCH}, "base": {"ref": "main"}},
        world.pull(BRANCH, "main", 9),
    ]
    assert run(client.trace(KEY, REPO, BRANCH)) == Trace(True, 4)
    world.instead["GET pulls"] = answers(200, ["odd"])
    assert run(client.trace(KEY, REPO, BRANCH)) == Trace(True, None)
    assert world.wrote() == []


@pytest.mark.parametrize(
    ("where", "status"),
    [("GET", 404), ("GET", 401), ("GET branches", 404), ("GET pulls", 403), ("GET pulls", 500)],
)
def test_not_found_counts_only_when_the_key_can_still_see(where: str, status: int) -> None:
    world = GitHubWorld(instead={where: answers(status)})
    assert run(world.client().trace(KEY, REPO, BRANCH)) is None


def test_an_archived_repository_can_still_tell() -> None:
    world = GitHubWorld(archived=True)
    world.pulls = [world.pull(BRANCH, "main", 9)]
    assert run(world.client().trace(KEY, REPO, BRANCH)) == Trace(False, 9)


def test_the_key_is_never_in_an_error_or_a_log_line(capsys: pytest.CaptureFixture[str]) -> None:
    key = SecretStr("github_pat_" + "S" * 70)
    with pytest.raises(NetError) as caught:
        run(GitHubWorld(instead={"GET": lost}).client().look(key, REPO))
    shown = capsys.readouterr()
    assert "SSSS" not in f"{caught.value!r}{shown.out}{shown.err}"
