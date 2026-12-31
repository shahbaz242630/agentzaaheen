"""A pretend GitHub with a real history: commits, trees and pull requests that fit together.

For tests of what changed between two commits. Nothing leaves the test: it answers through
``httpx.MockTransport``. ``refuse`` makes any address fail as GitHub would.
"""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import httpx


def blob(text: str) -> str:
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()


@dataclass(frozen=True)
class Made:
    sha: str
    files: Mapping[str, str]
    title: str
    at: datetime
    parents: tuple[str, ...]


@dataclass
class PretendGitHub:
    """One repository, ``owner/<name>``. ``push`` and ``merge`` move its main branch."""

    repo: str
    start: datetime
    branch: str = "main"
    commits: dict[str, Made] = field(default_factory=dict)
    head: str = ""
    pulls: list[dict[str, object]] = field(default_factory=list)
    gone: set[str] = field(default_factory=set)
    refusals: list[tuple[re.Pattern[str], httpx.Response]] = field(default_factory=list)
    seen: list[str] = field(default_factory=list)
    ticks: int = 0

    # ---- making history

    def _made(self, files: Mapping[str, str], title: str, parents: tuple[str, ...]) -> str:
        self.ticks += 1
        at = self.start + timedelta(minutes=self.ticks)
        sha = hashlib.sha1(f"{self.repo}{self.ticks}{title}".encode(), usedforsecurity=False).hexdigest()
        self.commits[sha] = Made(sha, dict(files), title, at, parents)
        return sha

    def _after(self, changes: Mapping[str, str | None], base: str) -> dict[str, str]:
        files = dict(self.commits[base].files) if base else {}
        for path, text in changes.items():
            if text is None:
                files.pop(path)
            else:
                files[path] = text
        return files

    def push(self, changes: Mapping[str, str | None], title: str) -> str:
        """A commit straight on the main branch."""
        parents = (self.head,) if self.head else ()
        self.head = self._made(self._after(changes, self.head), title, parents)
        return self.head

    def merge(
        self,
        number: int,
        changes: Mapping[str, str | None],
        title: str,
        *,
        how: str = "squash",
        into: str | None = None,
    ) -> str:
        """A merged pull request: squashed into one commit, or with a merge commit over its own two."""
        if how == "squash":
            sha = self.push(changes, f"{title} (#{number})")
        else:
            first = self._made(self._after({}, self.head), "wip", (self.head,))
            second = self._made(self._after(changes, self.head), "more wip", (first,))
            files = self.commits[second].files
            sha = self.head = self._made(files, f"Merge pull request #{number}", (self.head, second))
        self.pulls.append(
            {"number": number, "title": title, "state": "closed", "merge_commit_sha": sha,
             "merged_at": self.commits[sha].at.isoformat(), "updated_at": self.commits[sha].at.isoformat(),
             "base": {"ref": into or self.branch}}
        )  # fmt: skip
        return sha

    def open_pull(self, number: int, title: str, *, draft: bool = False) -> None:
        at = self.start.isoformat()
        self.pulls.append({"number": number, "title": title, "state": "open", "draft": draft,
                           "merged_at": None, "updated_at": at, "merge_commit_sha": None,
                           "base": {"ref": self.branch}})  # fmt: skip

    def rewrite(self, changes: Mapping[str, str | None], title: str, *, onto: str) -> str:
        """A force-push: the main branch starts again from ``onto``."""
        self.head = self._made(self._after(changes, onto), title, (onto,))
        return self.head

    # ---- making it fail

    def refuse(self, path: str, status: int, headers: Mapping[str, str] | None = None) -> None:
        """Every address that matches ``path`` answers ``status`` from now on."""

        self.answer(path, httpx.Response(status, headers=dict(headers or {})))

    def answer(self, path: str, said: httpx.Response) -> None:
        """Every address that matches ``path`` gets this answer from now on."""
        self.refusals.insert(0, (re.compile(path), said))

    def used_up(self, path: str = "/repos/") -> None:
        """The hourly allowance is used up: a failure that passes, and that no client waits for."""
        self.refuse(path, 403, {"X-RateLimit-Remaining": "0"})

    def heal(self) -> None:
        self.refusals.clear()

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.serve)

    # ---- answering

    def serve(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911  # one answer per address
        path = request.url.path
        self.seen.append(path)
        for pattern, said in self.refusals:
            if pattern.search(path):
                return httpx.Response(said.status_code, headers=said.headers, content=said.content)
        root = f"/repos/{self.repo}"
        if request.method != "GET" or not path.startswith(root):
            return httpx.Response(404)
        rest, query = path.removeprefix(root), request.url.params
        if rest == "":
            return httpx.Response(200, json={"default_branch": self.branch, "pushed_at": None})
        if rest == f"/git/ref/heads/{self.branch}":
            return httpx.Response(200, json={"object": {"sha": self.head}})
        if rest == "/languages":
            return httpx.Response(200, json={"TypeScript": 10})
        if rest == "/pulls":
            return httpx.Response(200, json=[p for p in reversed(self.pulls) if p["state"] == query["state"]])
        if found := re.fullmatch(r"/commits/([0-9a-f]{40})/pulls", rest):
            return httpx.Response(200, json=[p for p in self.pulls if p["merge_commit_sha"] == found[1]])
        if found := re.fullmatch(r"/git/trees/([0-9a-f]{40})", rest):
            return self._tree(found[1])
        if found := re.fullmatch(r"/contents/(.+)", rest):
            return self._file(found[1], query["ref"])
        if found := re.fullmatch(r"/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})", rest):
            return self._compare(found[1], found[2], int(query["page"]), int(query["per_page"]))
        return httpx.Response(404)

    def _known(self, sha: str) -> Made | None:
        return None if sha in self.gone else self.commits.get(sha)

    def _tree(self, sha: str) -> httpx.Response:
        made = self._known(sha)
        if made is None:
            return httpx.Response(404)
        tree = [{"path": p, "type": "blob", "size": len(t), "sha": blob(t)} for p, t in made.files.items()]
        return httpx.Response(200, json={"tree": tree, "truncated": False})

    def _file(self, path: str, sha: str) -> httpx.Response:
        made = self._known(sha)
        if made is None or path not in made.files:
            return httpx.Response(404)
        content = base64.b64encode(made.files[path].encode()).decode()
        return httpx.Response(200, json={"encoding": "base64", "content": content})

    def _line(self, sha: str) -> set[str]:
        found, todo = set[str](), [sha]
        while todo:
            at = todo.pop()
            if at not in found:
                found.add(at)
                todo += self.commits[at].parents
        return found

    def _compare(self, base: str, head: str, page: int, size: int) -> httpx.Response:
        if self._known(base) is None or self._known(head) is None:
            return httpx.Response(404)
        new = sorted(self._line(head) - self._line(base), key=lambda s: self.commits[s].at)
        status = "ahead" if base in self._line(head) else "diverged" if new else "behind"
        shown = [self.commits[s] for s in new[(page - 1) * size : page * size]]
        commits = [
            {"sha": m.sha, "commit": {"message": m.title, "committer": {"date": m.at.isoformat()}},
             "parents": [{"sha": p} for p in m.parents]}
            for m in shown
        ]  # fmt: skip
        before, after = self.commits[base].files, self.commits[head].files
        files = [
            {"filename": to, "previous_filename": was, "status": "renamed"}
            for to in after.keys() - before.keys()
            for was in before.keys() - after.keys()
            if after[to].splitlines()[:1] == before[was].splitlines()[:1]
        ]
        body = {"status": status, "total_commits": len(new), "commits": commits}
        return httpx.Response(200, json=body | ({"files": files} if page == 1 else {}))
