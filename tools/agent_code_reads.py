"""Where an agent's ``github.read`` reads a pull request or a file: its own repository (agent quality #3).

The key is picked by the one GitHub rule (``GitHubKeys``, G25): the workspace's
GitHub connection in the vault, else the key given at start with the
workspace's saved repository. It is looked up at that moment, opened for that
one read and never kept. A workspace with no key, or no repository yet, reads
nothing (the tool then says GitHub is not connected).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.sdk import CodeFileRead, PullRequestRead
from agentzaaheen.core.sdk.code_review import OpenPulls
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.plugins.connectors import github
from tools.dashboard_github_keys import GitHubKeys
from tools.dashboard_profile import Repos


@dataclass(frozen=True)
class AgentCodeReads:
    """Reads one workspace's repository with that workspace's own GitHub key (``CodeReads``)."""

    keys: GitHubKeys
    saved: Repos
    transport: httpx.AsyncBaseTransport | None = None

    async def open_pulls(self, workspace: WorkspaceRow) -> OpenPulls | None:
        """The workspace's repository's open pull requests; ``None`` if GitHub is not connected."""
        async with self._code(workspace) as code:
            return None if code is None else await code.open_pulls()

    async def pull_request(self, workspace: WorkspaceRow, number: int) -> PullRequestRead | None:
        """Pull request ``number`` of the workspace's repository; ``None`` if GitHub is not connected."""
        async with self._code(workspace) as code:
            return None if code is None else await code.pull_request(number)

    async def code_file(self, workspace: WorkspaceRow, path: str, ref: str | None) -> CodeFileRead | None:
        """One file of the workspace's repository at ``ref``; ``None`` if GitHub is not connected."""
        async with self._code(workspace) as code:
            return None if code is None else await code.file(path, ref)

    @asynccontextmanager
    async def _code(self, workspace: WorkspaceRow) -> AsyncIterator[github.GitHubCode | None]:
        saved = (await self.saved()).get(workspace.slug)
        read = await self.keys.for_workspace(workspace, saved, use="agent code read")
        if read is None or read.repo is None:
            yield None
            return
        async with JsonClient(
            github.BASE_URL,
            policy=NetPolicy(allowed_hosts=github.ALLOWED_HOSTS),
            headers=github.API_HEADERS,
            secret_headers={"Authorization": SecretStr(f"Bearer {read.key.get_secret_value()}")},
            transport=self.transport,
        ) as http:
            yield github.GitHubCode(http, read.repo)
