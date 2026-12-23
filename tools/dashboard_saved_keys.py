"""The GitHub key a new project may be connected with: one another project's connection already holds (S1a).

Add a project lists the repositories the GitHub keys on this server can read, so
the repository picked there should work at once. The key is not shared: the
project gets a connection of its own, made by the ordinary signed connect
(``use_saved_key``, ``core.api.connections``) with the key this module finds:

1. **Only for the owner.** Nobody else's request opens a key or asks GitHub anything.
2. **Only the project's own repository**, the one saved when it was added. A
   request naming another one finds no key, whatever the keys cover.
3. The key is that of another active project's working GitHub connection in this
   install (or the one given at start, tried last), and only one that lists the
   repository now. Each key is opened for that one question, ``GET /user/repos``,
   as the Add a project form already asks it; nothing in a repository is read.

The key goes only to the connect that asked: never to the page, a log line or an
error. Its end date goes with it, so the new connection warns at the same time.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime

import httpx

from agentzaaheen.core.api.connections import SavedKey
from agentzaaheen.core.api.principal import current
from agentzaaheen.core.policy import Operation, may_on_dashboard
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, get_logger, say
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.plugins.connectors.github import GitHubRepos
from tools.dashboard_adding import with_github
from tools.dashboard_github_keys import GitHubKeys

# GitHub answered and turned this key away (ended, revoked): it covers nothing, and trying again won't help.
_DEAD_KEY = frozenset({SourceErrorCode.AUTH, SourceErrorCode.REFUSED})


class SavedGitHub:
    """Finds the GitHub key already on this server that can read a project's own repository."""

    def __init__(
        self,
        keys: GitHubKeys,
        repos: Callable[[], Awaitable[Mapping[str, str]]],
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._keys = keys
        self._repos = repos  # the repository saved for each project, by its address
        self._transport = transport
        self._clock = clock
        self._log = get_logger("agentzaaheen.github")

    async def saved(
        self, workspace: WorkspaceRow, settings: Mapping[str, str | Sequence[str]] | None
    ) -> SavedKey | None:
        """The key that covers ``workspace``'s saved repository, if the owner asks and one does.

        ``settings`` are the connect's; ``None`` only asks whether there is a key. Raises
        ``SourceError`` if no key covers it but GitHub did not answer for one of them.
        """
        if not self._owner_asks():
            return None
        repo = (await self._repos()).get(workspace.slug)
        if repo is None or (settings is not None and settings.get("repo") != repo):
            return None
        unanswered: SourceError | None = None
        async for held in self._keys.held_by_others(workspace):
            try:
                names = await with_github(held.key, self._transport, lambda http: GitHubRepos(http).names())
            except SourceError as exc:
                if exc.code not in _DEAD_KEY:
                    unanswered = unanswered or exc
                continue
            if repo.lower() not in {name.lower() for name in names}:
                continue
            if settings is not None:
                say(self._log, "github_saved_key_found", workspace=workspace.slug, source=held.source)
            return SavedKey(held.key, self._still_ahead(await self._keys.ends(held)))
        if unanswered is not None:
            raise unanswered
        return None

    def _owner_asks(self) -> bool:
        """Whether the person asking may use a key saved on this server (the control checks it again)."""
        asking = current()
        if asking is None:  # sign-in off: this computer's owner
            return True
        return may_on_dashboard(asking.role, Operation.EDIT_TENANT_SETTINGS, self._clock())

    def _still_ahead(self, ends: datetime | None) -> datetime | None:
        """A date already past says nothing about a key GitHub has just accepted, so it is left out."""
        return ends if ends is not None and ends > self._clock() else None
