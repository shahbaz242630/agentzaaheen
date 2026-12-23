"""A pretend GitHub for publishing (ADR-SEC-024): one repository, its branches, files and pull requests.

:class:`GitHubWorld` answers over ``httpx.MockTransport`` as GitHub documents each call, so the real client is
tested whole; it keeps every request. No test reaches GitHub, and every name and key here is made up.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from urllib.parse import unquote

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.github_publish import (
    EXPIRY_HEADER,
    GITHUB_HOST,
    ROUTES,
    GitHubPublish,
    GitHubPublishHttp,
)

REPO = "corner-shop/website"
KEY = SecretStr("github_pat_" + "F" * 70)
HEAD = "a" * 40
ENDS = "2027-03-01 00:00:00 UTC"


async def public_address(_: str) -> Sequence[str]:
    return ["140.82.112.5"]


@dataclass
class GitHubWorld:
    """What the pretend GitHub holds and how it answers."""

    private: bool = True
    base: str = "main"
    archived: bool = False
    full_name: str = REPO
    protected: bool = False
    rules: list[dict[str, object]] | None = field(default_factory=list)  # None: that read is refused
    writes: frozenset[str] = frozenset({"git/blobs", "pulls", "git/refs"})  # what the key may write
    branches: dict[str, dict[str, bytes]] = field(default_factory=lambda: {"main": {"README.md": b"# Shop"}})
    pulls: list[dict[str, object]] = field(default_factory=list)
    # What one request does instead ("POST git/refs"): an answer, or an exception. Used until taken away.
    instead: dict[str, Callable[[], httpx.Response]] = field(default_factory=dict)
    seen: list[tuple[str, str, dict[str, object] | None]] = field(default_factory=list)
    headers: list[httpx.Headers] = field(default_factory=list)

    def client(self) -> GitHubPublish:
        return GitHubPublish(self.http(), endpoints=ROUTES)

    def http(self) -> GitHubPublishHttp:
        return GitHubPublishHttp(resolver=public_address, transport=httpx.MockTransport(self.handle))

    def wrote(self) -> list[str]:
        """The writes that carried something (a key's proof sends only {})."""
        return [f"{method} {path}" for method, path, body in self.seen if method != "GET" and body]

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Host"] == GITHUB_HOST
        path = unquote(request.url.raw_path.decode().partition("?")[0])
        body = json.loads(request.content) if request.content else None
        here = path.removeprefix(f"/repos/{REPO}").strip("/")
        assert path.startswith(f"/repos/{REPO}"), path
        self.seen.append((request.method, here, body))
        self.headers.append(request.headers)
        special = self.instead.get(f"{request.method} {here}".strip()) or self.instead.get(
            f"{request.method} {here.partition('/')[0]}"
        )
        if special is not None:
            return special()
        if request.method == "GET":
            return self._read(here, request)
        return self._write(request.method, here, body or {})

    def _read(self, here: str, request: httpx.Request) -> httpx.Response:
        if here == "":
            facts = {"full_name": self.full_name, "default_branch": self.base, "private": self.private,
                     "archived": self.archived}  # fmt: skip
            return httpx.Response(200, json=facts, headers={EXPIRY_HEADER: ENDS})
        if here.startswith("branches/"):
            name = here.removeprefix("branches/")
            if name not in self.branches:
                return httpx.Response(404, json={"message": "Branch not found"})
            return httpx.Response(200, json={"commit": {"sha": HEAD}, "protected": self.protected})
        if here.startswith("rules/branches/"):
            return httpx.Response(403) if self.rules is None else httpx.Response(200, json=self.rules)
        if here.startswith("contents/"):
            found = here.removeprefix("contents/") in self.branches[self.base]
            return httpx.Response(200 if found else 404, json={})
        assert here == "pulls", here
        head = request.url.params["head"].partition(":")[2]
        return httpx.Response(200, json=[p for p in self.pulls if p["head"]["ref"] == head])  # type: ignore[index]

    def _write(  # noqa: PLR0911  # one return per answer
        self, method: str, here: str, body: dict[str, object]
    ) -> httpx.Response:
        area = here.partition("/")[0] if here.startswith("contents") else here
        if ("git/blobs" if area == "contents" else area) not in self.writes:
            return httpx.Response(403, json={"message": "Resource not accessible by personal access token"})
        if not body:
            return httpx.Response(422, json={"message": "Invalid request."})
        if here == "git/refs":
            name = str(body["ref"]).removeprefix("refs/heads/")
            if name in self.branches:
                return httpx.Response(422, json={"message": "Reference already exists"})
            self.branches[name] = dict(self.branches[self.base])
            return httpx.Response(201, json={"ref": body["ref"]})
        if area == "contents":
            assert method == "PUT"
            files, name = self.branches[str(body["branch"])], here.removeprefix("contents/")
            if name in files and "sha" not in body:
                return httpx.Response(422, json={"message": '"sha" wasn\'t supplied.'})
            files[name] = base64.b64decode(str(body["content"]))
            return httpx.Response(201, json={})
        assert here == "pulls", here
        self.pulls.append(self.pull(str(body["head"]), str(body["base"]), len(self.pulls) + 7))
        return httpx.Response(201, json=self.pulls[-1])

    def pull(self, branch: str, base: str, number: int, repo: str = REPO) -> dict[str, object]:
        head = {"ref": branch, "repo": {"full_name": repo}}
        return {
            "number": number,
            "html_url": "https://evil.example/pull/1",
            "head": head,
            "base": {"ref": base},
        }


def answers(status: int, body: object = None) -> Callable[[], httpx.Response]:
    return lambda: httpx.Response(status, json=body if body is not None else {})


def lost() -> httpx.Response:
    """The request left, and no answer ever came."""
    raise httpx.ReadTimeout("made up")


def unreachable() -> httpx.Response:
    """The request never left."""
    raise httpx.ConnectError("made up")
