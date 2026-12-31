"""``GitHubChanges``: what it asks GitHub, and the answers it refuses (31 Dec 2026)."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

import pytest

from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.sdk.repo_changes import RepoTip
from agentzaaheen.plugins.connectors.github import GitHubChanges

A, B, C = "a" * 40, "b" * 40, "c" * 40
AT = "2026-12-01T08:00:00Z"
COMMIT = {
    "sha": B,
    "commit": {"message": "\n One line\nmore", "committer": {"date": AT}},
    "parents": [{"sha": A}],
}
SAME = {"status": "ahead", "total_commits": 1, "commits": [COMMIT]}


class Answers:
    """A ``JsonReader`` that answers from a table; an error in it is raised."""

    def __init__(self, table: Mapping[str, Any]) -> None:
        self.table = table
        self.asked: list[tuple[str, dict[str, str]]] = []

    def _of(self, path: str, params: Mapping[str, str]) -> Any:
        self.asked.append((path, dict(params)))
        found = self.table[path.removeprefix("/repos/owner/shop")]
        if callable(found):
            found = found(params)
        if isinstance(found, Exception):
            raise found
        return found

    async def get_json(self, path: str, params: Mapping[str, str]) -> dict[str, object]:
        return self._of(path, params)  # type: ignore[no-any-return]

    async def get_json_list(self, path: str, params: Mapping[str, str]) -> list[object]:
        return self._of(path, params)  # type: ignore[no-any-return]


def ask[T](table: Mapping[str, Any], use: Callable[[GitHubChanges], Awaitable[T]]) -> T:
    async def body() -> T:
        return await use(GitHubChanges(Answers(table), "owner/shop"))

    return asyncio.run(body())


def refused(status: int, code: SourceErrorCode = SourceErrorCode.REFUSED) -> SourceError:
    return SourceError(code, "no", status=status)


def test_the_tip_is_the_default_branchs_newest_commit() -> None:
    table = {"": {"default_branch": "release/1"}, "/git/ref/heads/release/1": {"object": {"sha": A}}}
    assert ask(table, lambda g: g.tip()) == RepoTip("release/1", A)


def test_a_comparison_gives_first_lines_renames_and_a_count() -> None:
    files = [
        {"status": "renamed", "filename": "b.md", "previous_filename": "a.md"},
        {"status": "renamed", "filename": "../b.md", "previous_filename": "a.md"},
        {"status": "renamed", "filename": "c.md"},
        {"status": "added", "filename": "d.md"},
    ]
    found = ask({f"/compare/{A}...{B}": SAME | {"files": files}}, lambda g: g.history(A, B))
    assert found is not None
    assert (found.moved, found.total, found.renames) == ("ahead", 1, {"b.md": "a.md"})
    assert (found.commits[0].title, found.commits[0].parents) == ("One line", (A,))


def test_a_long_comparison_reads_its_first_and_newest_pages() -> None:
    pages: list[str] = []

    def page(params: Mapping[str, str]) -> dict[str, Any]:
        pages.append(params["page"])
        return SAME | {"total_commits": 950}

    found = ask({f"/compare/{A}...{B}": page}, lambda g: g.history(A, B))
    assert found is not None
    assert (pages, found.total) == (["1", "9", "10"], 950)


def test_a_commit_that_is_gone_is_none_and_any_other_refusal_is_an_error() -> None:
    gone = {f"/compare/{A}...{B}": refused(404), f"/git/trees/{A}": refused(404)}
    assert ask(gone, lambda g: g.history(A, B)) is None
    assert ask(gone, lambda g: g.files(A)) is None
    with pytest.raises(SourceError) as caught:
        ask({f"/compare/{A}...{B}": refused(403, SourceErrorCode.AUTH)}, lambda g: g.history(A, B))
    assert caught.value.operation == f"GET /repos/owner/shop/compare/{A}...{B}"


def test_a_commit_that_goes_away_between_two_pages_is_an_error() -> None:
    def page(params: Mapping[str, str]) -> object:
        return SAME | {"total_commits": 101} if params["page"] == "1" else refused(404)

    with pytest.raises(SourceError):
        ask({f"/compare/{A}...{B}": page}, lambda g: g.history(A, B))


def test_only_merged_pull_requests_count() -> None:
    main = {"ref": "main"}
    merged = {"number": 2, "title": "Two\nlines", "merged_at": AT, "merge_commit_sha": B, "base": main}
    closed = {"number": 1, "title": "Never", "merged_at": None, "merge_commit_sha": C, "base": main}
    side = merged | {"number": 4, "base": {"ref": "side"}}
    odd = merged | {"number": 3, "merge_commit_sha": None}
    table = {
        "/pulls": [closed, side, merged, odd],
        f"/commits/{B}/pulls": [closed, side, merged],
        f"/commits/{C}/pulls": [],
    }
    found = ask(table, lambda g: g.merged("main"))
    assert [(p.number, p.title, p.commit) for p in found] == [(2, "Two", B), (3, "Two", None)]
    pull = ask(table, lambda g: g.pull_of(B, "main"))
    assert pull is not None
    assert (pull.number, pull.merged_at) == (2, datetime(2026, 12, 1, 8, 0, tzinfo=UTC))
    assert ask(table, lambda g: g.pull_of(C, "main")) is None
    with pytest.raises(SourceError) as caught:
        ask({"/pulls": refused(503, SourceErrorCode.UNAVAILABLE)}, lambda g: g.merged("main"))
    assert caught.value.operation == "GET /repos/owner/shop/pulls"


def test_a_file_list_that_was_cut_short_is_too_much_not_a_list() -> None:
    with pytest.raises(SourceError) as caught:
        ask({f"/git/trees/{A}": {"truncated": True, "tree": []}}, lambda g: g.files(A))
    assert caught.value.code is SourceErrorCode.TOO_MUCH_DATA


@pytest.mark.parametrize(
    "wrong",
    [
        {"status": "odd"},
        {"commits": None},
        {"commits": [COMMIT | {"sha": "x"}]},
        {"commits": [COMMIT | {"commit": {"message": "x"}}]},
        {"total_commits": "many"},
    ],
)
def test_an_odd_answer_is_refused_not_guessed(wrong: dict[str, Any]) -> None:
    with pytest.raises(SourceError):
        ask({f"/compare/{A}...{B}": SAME | wrong}, lambda g: g.history(A, B))


def test_a_message_that_is_no_text_is_a_commit_without_words() -> None:
    odd = COMMIT | {"commit": {"message": None, "committer": {"date": AT}}}
    found = ask({f"/compare/{A}...{B}": SAME | {"commits": [odd]}}, lambda g: g.history(A, B))
    assert found is not None
    assert found.commits[0].title == ""


@pytest.mark.parametrize("repo", ["shop", "owner/..", "owner/shop/x", "https://made-up.example"])
def test_only_owner_and_name_make_a_repository(repo: str) -> None:
    with pytest.raises(ValueError, match="owner/name"):
        GitHubChanges(Answers({}), repo)


def test_a_commit_is_named_by_its_full_id() -> None:
    with pytest.raises(ValueError, match="full id"):
        ask({}, lambda g: g.files("main"))


def test_whether_more_files_could_tell_of_a_service_than_were_read() -> None:
    def tree(*paths: str, size: int = 10) -> dict[str, Any]:
        entries = [{"path": p, "type": "blob", "size": size, "sha": A} for p in paths]
        return {"truncated": False, "tree": entries}

    text = {"encoding": "base64", "content": base64.b64encode(b"https://api.openai.com").decode()}
    few = ask({f"/git/trees/{A}": tree("src/api.ts"), "/contents/src/api.ts": text}, lambda g: g.services(A))
    assert (few.found, few.read, few.capped) == ({"openai": ("src/api.ts",)}, 1, False)
    odd = {f"/git/trees/{A}": tree("src/api.ts"), "/contents/src/api.ts": text | {"content": "/w=="}}
    assert ask(odd, lambda g: g.services(A)).capped  # not text: it could not be looked at
    big = ask({f"/git/trees/{A}": tree("src/api.ts", size=10**6)}, lambda g: g.services(A))
    assert (big.read, big.capped) == (0, True)
    with pytest.raises(SourceError):
        ask({f"/git/trees/{A}": refused(404)}, lambda g: g.services(A))
