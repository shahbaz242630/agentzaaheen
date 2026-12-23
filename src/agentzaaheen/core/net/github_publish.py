"""The one client that may write to GitHub: a new branch, one new file, one pull request (ADR-SEC-024, F23).

Beside the read-only GitHub connector and never part of it (as the email sender is beside its reader): its own
key, its own code, its own short list of calls.

- **A closed list.** :data:`ROUTES` is every call it can make. It is built with the ``endpoints`` of the
  ``github-publish`` manifest and refuses to start unless the two lists are the same, so neither can grow
  alone. There is no route that merges, updates a branch, deletes, or touches GitHub Actions.
- **Never over an existing file.** :meth:`GitHubPublish.add_file` never sends the ``sha`` GitHub requires to
  replace a file, so GitHub itself refuses a path that is taken; and it writes only to a branch of ours
  (``agentzaaheen/publish-...``), checked here.
- **One attempt each.** A write that left and got no clear answer is ``unknown``: the caller settles it by
  looking (:meth:`GitHubPublish.trace`), never by sending it again.
- **The key's proof** (:meth:`GitHubPublish.prove`), when a key is connected. Reads show the repository and
  its default branch. Then creates with an **empty** body, each on a route that needs a field, so none can
  act: 422 where the key must be able to write (contents, pull requests), and a refusal where it must not
  (deployments, Actions variables, deploy keys: the last needs Administration). A key that can do more than
  asked is refused.

GitHub's facts used here (docs.github.com/en/rest, read 23 Dec 2026): ``GET /repos/{owner}/{repo}`` and
``GET .../rules/branches/{branch}`` need Metadata read; ``GET .../branches/{branch}`` and ``.../contents``
Contents read; ``GET .../pulls`` Pull requests read; ``POST .../git/refs``, ``POST .../git/blobs`` and
``PUT .../contents/{path}`` Contents write; ``POST .../pulls`` Pull requests write. The branch-protection
endpoint needs Administration, which is never asked for, so protection comes from the ``protected`` flag of
the branch and its active rules.

Transport: ``core.net.oauth_http.FixedHttp`` (https to one fixed host, pinned to a public address, no
redirects, a size cap). The key travels only in the ``Authorization`` header. GitHub's words are never logged
or shown.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.oauth_http import FixedHttp, HttpAnswer
from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.sdk import REPO_PATTERN
from agentzaaheen.core.sdk.publish import (
    BASE_BRANCH,
    BRANCH_PREFIX,
    Protection,
    RepoFacts,
    Step,
    Trace,
    step_for,
)

GITHUB_HOST = "api.github.com"
API_VERSION = "2022-11-28"
EXPIRY_HEADER = "github-authentication-token-expiration"
MAX_ANSWER = 512 * 1024

REPO = "GET /repos/{owner}/{repo}"
BRANCH = "GET /repos/{owner}/{repo}/branches/{branch}"
RULES = "GET /repos/{owner}/{repo}/rules/branches/{branch}"
CONTENTS = "GET /repos/{owner}/{repo}/contents/{path}"
PULLS = "GET /repos/{owner}/{repo}/pulls"
NEW_REF = "POST /repos/{owner}/{repo}/git/refs"
NEW_FILE = "PUT /repos/{owner}/{repo}/contents/{path}"
NEW_PULL = "POST /repos/{owner}/{repo}/pulls"
NEW_BLOB = "POST /repos/{owner}/{repo}/git/blobs"
NEW_DEPLOYMENT = "POST /repos/{owner}/{repo}/deployments"
NEW_VARIABLE = "POST /repos/{owner}/{repo}/actions/variables"
NEW_DEPLOY_KEY = "POST /repos/{owner}/{repo}/keys"
READS = (REPO, BRANCH, RULES, CONTENTS, PULLS)
WRITES = (NEW_REF, NEW_FILE, NEW_PULL)
# Sent only with {} (each needs a field, so none can act), and only to prove a key.
MUST_WRITE = {NEW_BLOB: "publisher.needs_contents", NEW_PULL: "publisher.needs_pull_requests"}
MUST_NOT_WRITE = (NEW_DEPLOYMENT, NEW_VARIABLE, NEW_DEPLOY_KEY)
ROUTES: frozenset[str] = frozenset({*READS, *WRITES, *MUST_WRITE, *MUST_NOT_WRITE})

_REPO = re.compile(REPO_PATTERN)
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_OWN_BRANCH = re.compile(re.escape(BRANCH_PREFIX) + r"[0-9a-f-]{36}")
_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*){1,7}$")
_WHEN = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (UTC|[+-]\d{4})$")
_OK, _UNAUTHORIZED, _FORBIDDEN, _NOT_FOUND, _UNPROCESSABLE = 200, 401, 403, 404, 422


class GitHubPublishHttp(FixedHttp):
    """Pinned https to GitHub's API host only, answering lists too (as ``{"items": [...]}``)."""

    KEPT_HEADERS = frozenset({EXPIRY_HEADER})

    def __init__(
        self, *, resolver: Resolver = resolve, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        super().__init__(
            hosts=frozenset({GITHUB_HOST}),
            vendor="GitHub",
            logger="agentzaaheen.net.github_publish",
            resolver=resolver,
            transport=transport,
        )

    def _object(self, value: object) -> dict[str, object]:
        return {"items": value} if isinstance(value, list) else super()._object(value)

    async def call(  # what, where, the key, then the query or the body
        self,
        method: str,
        path: str,
        token: SecretStr,
        *,
        params: Mapping[str, str] | None = None,
        content: bytes | None = None,
    ) -> HttpAnswer:
        """One request with the key; any status comes back."""
        headers = {
            "Authorization": f"Bearer {token.get_secret_value()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "agentzaaheen",  # GitHub refuses a request without one
        }
        if content is not None:
            headers["Content-Type"] = "application/json"
        return await self._send(
            method, GITHUB_HOST, path, params=params or {}, content=content, headers=headers, limit=MAX_ANSWER
        )


class GitHubPublish:
    """Every call the publisher may make at GitHub, each named. Implements the policy's ``PublishHost``."""

    def __init__(self, http: GitHubPublishHttp, *, endpoints: Collection[str]) -> None:
        if frozenset(endpoints) != ROUTES:
            raise ValueError("the github-publish manifest's endpoints are not exactly this client's routes")
        self._http = http

    async def _call(  # noqa: PLR0913  # the route, the key, the repository, then what fills it and goes with it
        self,
        route: str,
        token: SecretStr,
        repo: str,
        *,
        place: str = "",
        params: Mapping[str, str] | None = None,
        body: Mapping[str, object] | None = None,
    ) -> HttpAnswer:
        """One of :data:`ROUTES` with its parts placed safely; nothing else can be sent from here."""
        if route not in ROUTES or not _REPO.fullmatch(repo):
            raise NetError(NetErrorCode.BLOCKED, "not one of the publisher's calls")
        owner, _, name = repo.partition("/")
        if set(name) == {"."}:
            raise NetError(NetErrorCode.BLOCKED, "not a repository's name")
        method, _, template = route.partition(" ")
        path = template.replace("{owner}", owner).replace("{repo}", name)
        path = path.replace("{branch}", quote(place, safe="")).replace("{path}", quote(place, safe="/"))
        content = None if body is None else _json(body)
        return await self._http.call(method, path, token, params=params, content=content)

    # ---- reads

    async def look(  # noqa: PLR0911  # one return per answer
        self, token: SecretStr, repo: str
    ) -> RepoFacts | str:
        """The repository, its default branch and that branch's newest commit; or a ``publisher.*`` code."""
        try:
            answer = await self._call(REPO, token, repo)
        except NetError as exc:
            if exc.status is not None and 300 <= exc.status < 400:  # renamed or moved: never followed
                return "publisher.repo_moved"
            raise
        if answer.status == _UNAUTHORIZED:
            return "publisher.key_refused"
        if answer.status != _OK:
            return "publisher.repo_not_found" if answer.status == _NOT_FOUND else "publisher.no_clear_answer"
        name, base, private = (answer.body.get(k) for k in ("full_name", "default_branch", "private"))
        if not isinstance(name, str) or name.casefold() != repo.casefold():
            return "publisher.repo_moved"
        if answer.body.get("archived") is True:
            return "publisher.repo_archived"
        if not isinstance(base, str) or not BASE_BRANCH.fullmatch(base) or not isinstance(private, bool):
            return "publisher.odd_branch"
        branch = await self._call(BRANCH, token, repo, place=base)
        if branch.status == _FORBIDDEN:
            return "publisher.needs_contents"
        if branch.status == _NOT_FOUND:
            return "publisher.empty_repo"
        commit = branch.body.get("commit")
        head = commit.get("sha") if isinstance(commit, dict) else None
        if branch.status != _OK or not isinstance(head, str) or not _SHA.fullmatch(head):
            return "publisher.no_clear_answer"
        return RepoFacts(name, not private, base, head, _ends(answer.headers.get(EXPIRY_HEADER)))

    async def protection(self, token: SecretStr, repo: str, base: str) -> Protection:
        """What guards the default branch, as far as this key may read; ``UNKNOWN`` when either read fails."""
        try:
            branch = await self._call(BRANCH, token, repo, place=base)
            rules = await self._call(RULES, token, repo, place=base, params={"per_page": "100"})
        except NetError:
            return Protection.UNKNOWN
        items = rules.body.get("items") if rules.status == _OK else None
        if isinstance(items, list) and any(
            isinstance(r, dict) and r.get("type") == "pull_request" for r in items
        ):
            return Protection.PULL_REQUEST
        flag = branch.body.get("protected") if branch.status == _OK else None
        if flag is True or (isinstance(items, list) and items):
            return Protection.SOME_RULES
        return Protection.NONE if flag is False and isinstance(items, list) else Protection.UNKNOWN

    async def taken(self, token: SecretStr, repo: str, path: str, ref: str) -> bool | None:
        """Whether something is already at ``path`` in the commit ``ref``; ``None`` when that is not clear."""
        try:
            answer = await self._call(CONTENTS, token, repo, place=_file(path), params={"ref": ref})
        except NetError as exc:
            if exc.net_code is NetErrorCode.TOO_LARGE and exc.status == _OK:
                return True  # a file too big to read here is still there
            raise
        return {_OK: True, _NOT_FOUND: False}.get(answer.status)

    async def trace(self, token: SecretStr, repo: str, branch: str) -> Trace | None:
        """Our own branch and its pull request, if they are there; ``None`` when that cannot be told now.

        "Not there" counts only when the key still reads the repository, its default branch and its pull
        requests: GitHub answers 404 for what a key may not see, too. The branch is ours alone, so a pull
        request from it is ours whatever it now asks to merge into (a person may change that, or the default
        branch be renamed). An archived repository can still be read.
        """
        seen = await self.look(token, repo)
        if not isinstance(seen, RepoFacts) and seen != "publisher.repo_archived":
            return None
        ours = await self._call(BRANCH, token, repo, place=_own(branch))
        owner = repo.partition("/")[0]
        found = await self._call(
            PULLS, token, repo, params={"head": f"{owner}:{branch}", "state": "all", "per_page": "10"}
        )
        items = found.body.get("items")
        if ours.status not in {_OK, _NOT_FOUND} or found.status != _OK or not isinstance(items, list):
            return None
        numbers = [n for item in items if (n := _pull_of(item, repo, branch)) is not None]
        return Trace(ours.status == _OK, min(numbers, default=None))

    # ---- the key's proof

    async def prove(self, token: SecretStr, repo: str) -> str | None:
        """Whether the key can do what is needed and no more: ``None``, or a ``publisher.*`` code why not."""
        for route, missing in MUST_WRITE.items():
            answer = await self._call(route, token, repo, body={})
            if answer.status in {_FORBIDDEN, _NOT_FOUND}:
                return missing
            if answer.status != _UNPROCESSABLE:
                return "publisher.no_clear_answer"
        for route in MUST_NOT_WRITE:
            answer = await self._call(route, token, repo, body={})
            if answer.status in {_FORBIDDEN, _NOT_FOUND}:
                continue
            wide = answer.status in {400, 409, _UNPROCESSABLE} or 200 <= answer.status < 300
            return "publisher.key_too_wide" if wide else "publisher.no_clear_answer"
        return None

    # ---- the three writes, each at most once

    async def make_branch(self, token: SecretStr, repo: str, branch: str, head: str) -> Step:
        """Our new branch at ``head``. GitHub refuses one that is there already."""
        if not _SHA.fullmatch(head):
            raise NetError(NetErrorCode.BLOCKED, "a branch starts from a full commit id")
        return await self._write(
            NEW_REF, token, repo, body={"ref": f"refs/heads/{_own(branch)}", "sha": head}
        )

    async def add_file(  # noqa: PLR0913, PLR0917  # the key, where, what and the commit's words
        self, token: SecretStr, repo: str, branch: str, path: str, content: bytes, message: str
    ) -> Step:
        """One new file on our branch. No ``sha`` is ever sent, so GitHub refuses to replace a file."""
        body = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": _own(branch),
        }
        return await self._write(NEW_FILE, token, repo, place=_file(path), body=body)

    async def open_pull(  # noqa: PLR0913, PLR0917  # the key, where, from and to, and its words
        self, token: SecretStr, repo: str, branch: str, base: str, title: str, text: str
    ) -> Step:
        """The pull request from our branch into ``base``. Done only with its number."""
        body = {"title": title, "head": _own(branch), "base": base, "body": text}
        return await self._write(NEW_PULL, token, repo, body=body)

    async def _write(
        self, route: str, token: SecretStr, repo: str, *, body: Mapping[str, object], place: str = ""
    ) -> Step:
        try:
            answer = await self._call(route, token, repo, place=place, body=body)
        except NetError as exc:
            # It left (or GitHub answered something unreadable): it may have acted. Else it never left.
            return Step("unknown" if exc.went_out or exc.status is not None else "refused", exc.status)
        number = answer.body.get("number") if route == NEW_PULL else None
        step = step_for(answer.status, number if type(number) is int and number > 0 else None)
        if route == NEW_PULL and step.state == "done" and step.number is None:
            return Step("unknown", answer.status)
        return step


def _json(body: Mapping[str, object]) -> bytes:
    return json.dumps(dict(body), ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _own(branch: str) -> str:
    if not _OWN_BRANCH.fullmatch(branch):
        raise NetError(NetErrorCode.BLOCKED, "only a branch of ours is ever written or looked for")
    return branch


def _file(path: str) -> str:
    if not _PATH.fullmatch(path) or not path.endswith(".md"):
        raise NetError(NetErrorCode.BLOCKED, "only one Markdown file in a plain folder is ever added")
    return path


def _pull_of(item: object, repo: str, branch: str) -> int | None:
    """The number of a listed pull request that is exactly ours: our branch, in this repository."""
    if not isinstance(item, dict):
        return None
    head, number = item.get("head"), item.get("number")
    if not isinstance(head, dict) or type(number) is not int:
        return None
    source = head.get("repo")
    name = source.get("full_name") if isinstance(source, dict) else None
    same = isinstance(name, str) and name.casefold() == repo.casefold()
    return number if same and head.get("ref") == branch else None


def _ends(value: str | None) -> datetime | None:
    """The key's end date from GitHub's header, or ``None`` (no header: it never ends)."""
    match = _WHEN.fullmatch((value or "").strip())
    if match is None:
        return None
    zone = "+0000" if match.group(2) == "UTC" else match.group(2)
    try:
        return datetime.strptime(f"{match.group(1)} {zone}", "%Y-%m-%d %H:%M:%S %z").astimezone(UTC)
    except ValueError:
        return None


__all__ = ["GITHUB_HOST", "ROUTES", "GitHubPublish", "GitHubPublishHttp"]
