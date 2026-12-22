"""An agent's ``github.read`` of a pull request or a file reads its own repository (quality #3)."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen.core.store import WorkspaceRow
from tools.agent_code_reads import AgentCodeReads
from tools.dashboard_github_keys import GitHubKeys

SHOP = WorkspaceRow(UUID("00000000-0000-4000-8000-0000000000d1"), "shop", "Shop")
NEW = WorkspaceRow(UUID("00000000-0000-4000-8000-0000000000d2"), "new", "New")
KEY = SecretStr("github_pat_" + "k" * 40)


async def _saved() -> Mapping[str, str]:
    return {"shop": "owner/shop"}


def _serve(seen: list[str]) -> httpx.MockTransport:
    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url.path} {request.headers.get('Authorization', '')[:17]}")
        if request.url.path == "/repos/owner/shop/pulls/3":
            return httpx.Response(
                200,
                json={"title": "Fix", "body": "", "state": "open", "base": {"ref": "main"},
                      "head": {"ref": "fix", "sha": "e" * 40}, "changed_files": 0},
            )  # fmt: skip
        if request.url.path == "/repos/owner/shop/pulls/3/files":
            return httpx.Response(200, json=[])
        if request.url.path == "/repos/owner/shop/actions/runs":
            return httpx.Response(200, json={"total_count": 0, "workflow_runs": []})
        if request.url.path == "/repos/owner/shop/contents/a.py":
            content = base64.b64encode(b"x = 1\n").decode()
            return httpx.Response(
                200, json={"type": "file", "size": 6, "encoding": "base64", "content": content}
            )
        return httpx.Response(404)

    return httpx.MockTransport(serve)


def test_a_pull_request_and_a_file_are_read_with_the_workspaces_key_and_repository() -> None:
    seen: list[str] = []
    reads = AgentCodeReads(GitHubKeys(KEY), _saved, _serve(seen))
    pr = asyncio.run(reads.pull_request(SHOP, 3))
    found = asyncio.run(reads.code_file(SHOP, "a.py", None))
    assert pr is not None
    assert (pr.repo, pr.number, pr.title) == ("owner/shop", 3, "Fix")
    assert pr.checks is not None  # read with the same key; this commit has no runs
    assert pr.checks.counts == {}
    assert found is not None
    assert found.text == "x = 1\n"
    assert seen[0] == "/repos/owner/shop/pulls/3 Bearer github_pat"


def test_no_key_or_no_repository_reads_nothing() -> None:
    seen: list[str] = []
    no_key = AgentCodeReads(GitHubKeys(), _saved, _serve(seen))
    assert asyncio.run(no_key.pull_request(SHOP, 3)) is None
    no_repo = AgentCodeReads(GitHubKeys(KEY), _saved, _serve(seen))
    assert asyncio.run(no_repo.code_file(NEW, "a.py", None)) is None
    assert seen == []
