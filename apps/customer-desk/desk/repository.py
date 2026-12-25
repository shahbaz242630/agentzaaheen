"""A PUBLIC GitHub repository as something to bring: a few of its files, read once, read only.

The platform's own reader does the reading (which files say most, secret files never). This
module keeps it small and shut in:

- only ``api.github.com``, through the platform's checked client: no redirect, no sign-in, no
  token, so a private repository cannot be read at all;
- the visitor types a repository's name, never an address elsewhere;
- at most :data:`MAX_FILES` files, 500 KB an answer and 15 seconds; one repository at a time, on a
  thread of its own, so that a large list never holds up the app;
- what was read is kept for an hour, because GitHub allows an address without a sign-in only 60
  requests an hour. Of these some are kept for the organisers (:data:`KEPT_FOR_ORGANISERS`).

What it says is untrusted text like any file: fenced, and without lines that give orders to an
AI (``scout``).
"""

from __future__ import annotations

import asyncio
import re
from collections import deque
from collections.abc import Callable, Mapping
from datetime import datetime

import httpx

from agentzaaheen.core.net.client import JsonClient, NetPolicy
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.sdk.injection import injection_signs
from agentzaaheen.plugins.connectors.github import GitHubFiles
from desk.store import Tx

HOST = "api.github.com"
MAX_FILES = 6
MAX_PATHS_SHOWN = 150
PER_HOUR, KEPT_FOR_ORGANISERS = 60, 24  # requests
ONE_READ = MAX_FILES + 2  # the repository, its list and the files
_HOUR = 3_600.0
_SECONDS = 15.0
_KEPT, _KEPT_SECONDS = 20, 3_600.0
_ADDRESS = re.compile(
    r"(?:https://github\.com/)?([A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}?)(?:\.git)?/?"
)
_PATH = re.compile(r"[\w./ -]{1,120}")
_REPOSITORY_PATH = 3  # slashes in /repos/owner/name
_POLICY = NetPolicy(
    allowed_hosts=frozenset({HOST}),
    read_timeout_s=10.0,
    total_timeout_s=12.0,
    max_response_bytes=500 * 1024,
    max_attempts=1,
)
type Documents = list[tuple[str, str]]


class RepositoryError(Exception):
    """It was not read. ``code`` says why; ``status`` is the web's number for it."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.code, self.status = code, status


def name_of(address: str) -> str:
    """``owner/name`` from what the visitor typed; refused if it is anything but a GitHub repository."""
    found = _ADDRESS.fullmatch(address.strip())
    if found is None or found[1].rpartition("/")[2] in {".", ".."}:
        raise RepositoryError("repository.address", 422)
    return found[1]


class _Few:
    """The platform's reader asks through this: only public repositories, and only the first few files."""

    def __init__(self, http: JsonClient) -> None:
        self._http, self._files, self.asked = http, 0, 0

    async def get_json(self, path: str, params: Mapping[str, str]) -> dict[str, object]:
        """One answer of GitHub's."""
        if "/contents/" in path:
            self._files += 1
            if self._files > MAX_FILES:
                return {"encoding": "base64", "content": ""}  # an empty file is left out
        self.asked += 1
        found = await self._http.get_json(path, params)
        if "/git/trees/" in path and found.get("truncated") is not False:
            raise RepositoryError("repository.too_large", 413)
        if path.count("/") == _REPOSITORY_PATH and found.get("private") is not False:
            raise RepositoryError("repository.unknown", 404)
        return found

    async def get_json_list(self, path: str, params: Mapping[str, str]) -> list[object]:
        """Never needed here."""
        del path, params
        raise NetError(NetErrorCode.BLOCKED, "only files are read")


def _refusal(error: SourceError) -> RepositoryError:
    code = error.net_code if isinstance(error, NetError) else None
    if code is NetErrorCode.TOO_LARGE:
        return RepositoryError("repository.too_large", 413)
    # A renamed repository answers with a redirect, which is never followed.
    if code is NetErrorCode.BLOCKED or error.status in {404, 451}:
        return RepositoryError("repository.unknown", 404)
    return RepositoryError("repository.unavailable", 503)


class Repositories:
    """Reads public repositories, and remembers the last few for an hour."""

    def __init__(
        self,
        clock: Callable[[], datetime],
        monotonic: Callable[[], float],
        transport: httpx.AsyncBaseTransport | None = None,
        kept: int = 0,
    ) -> None:
        self._for_organisers = kept  # requests an hour
        self._clock, self._monotonic, self._transport = clock, monotonic, transport
        self._kept: dict[str, tuple[float, Documents]] = {}
        self._one = asyncio.Lock()
        self._asked: deque[tuple[float, bool]] = deque()  # when each request left, and if for an organiser

    def _room(self, *, organiser: bool) -> bool:
        """Whether GitHub would still answer a whole reading this hour, without what is kept."""
        now = self._monotonic()
        while self._asked and self._asked[0][0] <= now - _HOUR:
            self._asked.popleft()
        theirs = sum(1 for _, for_organiser in list(self._asked) if for_organiser)
        kept = 0 if organiser else max(0, self._for_organisers - theirs)
        return len(self._asked) + ONE_READ <= PER_HOUR - kept

    async def _fetch(self, name: str, *, organiser: bool) -> Documents:
        """Ask GitHub and pick what is shown. Runs in an event loop of its own, on a thread."""
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "customer-desk-demo"}
        try:
            async with (
                asyncio.timeout(_SECONDS),
                JsonClient(
                    f"https://{HOST}", policy=_POLICY, headers=headers, transport=self._transport
                ) as http,
            ):
                few = _Few(http)
                try:
                    bundle = await GitHubFiles(few, name).bundle(now=self._clock())
                finally:  # one reading at a time, so nobody else writes here
                    self._asked.extend([(self._monotonic(), organiser)] * few.asked)
        except SourceError as exc:
            raise _refusal(exc) from None
        paths = [path for path in bundle.paths if _PATH.fullmatch(path) and not injection_signs(path)]
        documents = [("list-of-files.txt", "\n".join(paths[:MAX_PATHS_SHOWN]))]
        return documents + [(file.path, file.text) for file in bundle.files if file.path in paths]

    async def read(self, name: str, *, organiser: bool = False) -> Documents:
        """The list of its files and the text of the most telling ones. Visitors leave some for organisers."""
        key, now = name.lower(), self._monotonic()
        if key in self._kept and now - self._kept[key][0] < _KEPT_SECONDS:
            return self._kept[key][1]
        try:
            async with asyncio.timeout(_SECONDS), self._one:
                if not self._room(organiser=organiser):
                    raise RepositoryError("repository.unavailable", 503)
                documents = await asyncio.to_thread(asyncio.run, self._fetch(name, organiser=organiser))
        except TimeoutError:
            raise RepositoryError("repository.unavailable", 503) from None
        self._kept.pop(key, None)
        self._kept[key] = (now, documents)
        while len(self._kept) > _KEPT:
            del self._kept[next(iter(self._kept))]
        return documents


def keep(tx: Tx, desk_id: str, documents: Documents) -> None:
    """Keep what was read on this desk, in place of an earlier repository."""
    tx.run("DELETE FROM brought WHERE desk_id = ?", desk_id)
    for place, (name, text) in enumerate(documents):
        tx.run(
            "INSERT INTO brought (desk_id, place, name, text) VALUES (?, ?, ?, ?)", desk_id, place, name, text
        )


def documents_of(tx: Tx, desk_id: str) -> Documents:
    """What was kept."""
    rows = tx.all("SELECT name, text FROM brought WHERE desk_id = ? ORDER BY place", desk_id)
    return [(row["name"], row["text"]) for row in rows]
