"""Adding a project on this laptop: the repositories the GitHub keys cover, and the laptop database.

Split from ``tools.dashboard``. The Board's Add a project form lists only the
repositories the read-only keys can read (``GET /user/repos``, names only):
each GitHub connection's in the vault and the key given at start (G25). A
repository none can read is refused in words before anything is saved: add
it to the key on GitHub first (ADR-039 amended 24 Oct). With no key at all,
the project is added without a repository and GitHub is connected for it on
Customize, Connectors.

Adding reads nothing in the repository and connects nothing: the page then runs
the owner's signed connect with the key that covers it (``tools.dashboard_saved_keys``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.adding import RepoOption
from agentzaaheen.core.api.profile import NotConnectedError
from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.policy import Added, LifecycleVerdict
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.plugins.connectors.github import ALLOWED_HOSTS, API_HEADERS, BASE_URL, GitHubRepos
from tools.dashboard_github_keys import GitHubKeys
from tools.dashboard_switches import LaptopSwitches


class LaptopAdding:
    """The Add a project form's backend: the repositories the GitHub keys cover, and the laptop's workspaces.

    The keys are each GitHub connection's in the vault and the key given at start (``GitHubKeys``, G25),
    looked up at each request: a GitHub connected on the page lists its repositories at once.
    """

    def __init__(
        self,
        switches: LaptopSwitches,
        keys: GitHubKeys,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._switches = switches
        self._keys = keys
        self._transport = transport

    @property
    def connected(self) -> bool:
        """True if GitHub may be read at all (a key given at start, or a vault to connect it in)."""
        return self._keys.possible

    async def repos(self) -> list[RepoOption]:
        """Every repository the keys cover, with the workspace that already reads it.

        Raises ``NotConnectedError`` when no GitHub key is connected yet.
        """
        used = {repo.lower(): slug for slug, repo in (await self._switches.repos_in_use()).items()}
        return [RepoOption(repo=name, used_by=used.get(name.lower())) for name in await self._names()]

    async def add(self, name: str, repo: str | None) -> Added:
        """Add a project; a repository no key can read is refused before anything is saved."""
        if repo is not None:
            try:
                covered = {n.lower(): n for n in await self._names()}
            except NotConnectedError:
                covered = {}
            if repo.lower() not in covered:
                return Added(LifecycleVerdict.REPO_NOT_COVERED)
            repo = covered[repo.lower()]  # spelled as GitHub spells it
        return await self._switches.add_workspace(name, repo)

    async def active(self) -> list[WorkspaceRow]:
        """The workspaces the dashboard serves."""
        return await self._switches.active()

    async def _names(self) -> list[str]:
        """Every repository any key covers, each once; one key failing is skipped if another answers."""
        keys = await self._keys.keys()
        if not keys:
            raise NotConnectedError
        names: dict[str, str] = {}
        failed: SourceError | None = None
        for key in keys:
            try:
                found = await with_github(key, self._transport, lambda http: GitHubRepos(http).names())
            except SourceError as exc:
                failed = failed or exc
                continue
            for name in found:
                names.setdefault(name.lower(), name)
        if not names and failed is not None:
            raise failed
        return list(names.values())


async def with_github[T](
    token: SecretStr | None,
    transport: httpx.AsyncBaseTransport | None,
    use: Callable[[JsonClient], Awaitable[T]],
) -> T:
    """Run ``use`` with a read-only GitHub client that carries the token (never logged)."""
    if token is None:  # pragma: no cover  # callers check ``connected`` first
        raise RuntimeError("no GitHub token was given")
    async with JsonClient(
        BASE_URL,
        policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
        headers=API_HEADERS,
        secret_headers={"Authorization": SecretStr(f"Bearer {token.get_secret_value()}")},
        transport=transport,
    ) as http:
        return await use(http)
