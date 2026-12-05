"""Connecting GitHub from the dashboard: the token's proof and the Code card (F21 slice 3).

- **Key:** a fine-grained token (``github_pat_...``) only; a classic token
  (``ghp_...``) carries broad scopes and is refused by its format.
- **Read probe:** ``GET /user/repos`` (one repository), which any working
  fine-grained token may call. GitHub says when the token ends in the
  ``github-authentication-token-expiration`` header; that date is kept.
- **Write probe:** ``POST /repos/{repo}/git/blobs`` with an empty body, on the
  chosen repository (the ``repo`` setting, checked against its pattern before
  it is placed). A blob needs its content, so even a token with Contents write
  (the power to push code, the biggest risk) changes nothing: GitHub answers
  422. A read-only token is refused first with 403. A token that cannot see the
  repository at all gets 404, which proves nothing, so it is refused too.
  A fine-grained token holds a permission per area, so nine more creates on
  the same repository follow (:data:`WRITE_PATHS`: pulls, labels, milestones,
  hooks, deployments, statuses, Actions variables, dispatches, deploy keys),
  each with ``{}``, stopping at the first not refused; the core checks every one
  was refused. Verified 5 Dec 2026 with a real read-only token: 403 on every route.
- **Reader:** the existing :class:`GitHubSource` for the ``repo`` setting.
- **Card:** the same Code card the laptop's dashboard shows today.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from pydantic import SecretStr

from agentzaaheen.core.sdk import (
    CardRecipe,
    ConnectorBatch,
    ConnectSettings,
    JsonReader,
    ProbeHttp,
    ProbeResult,
    RepoHealth,
    WriteRefusal,
    fill_path,
    judge_read,
    judge_writes,
)
from agentzaaheen.plugins.connectors.github.adapter import API_HEADERS, GitHubSource
from agentzaaheen.plugins.connectors.github.mapping import SOURCE

READ_PATH = "/user/repos"
WRITE_PATH = "/repos/{repo}/git/blobs"  # the first write probe; {repo} is the owner/name setting
# Exactly the manifest's write_probes, in its order, each POSTed with {} on the chosen repository: a
# fine-grained token holds a permission per area, so each area it could write is tried. Every route needs
# a field the empty body leaves out. Verified 5 Dec 2026 with a real read-only token: 403 on every route.
# (Not issues, releases or git/refs: GitHub checks those bodies first, 422 even for a read-only token.)
WRITE_PATHS = (
    WRITE_PATH,
    "/repos/{repo}/pulls",
    "/repos/{repo}/labels",
    "/repos/{repo}/milestones",
    "/repos/{repo}/hooks",
    "/repos/{repo}/deployments",
    "/repos/{repo}/statuses/" + "0" * 40,
    "/repos/{repo}/actions/variables",
    "/repos/{repo}/dispatches",
    "/repos/{repo}/keys",
)
EXPIRY_HEADER = "github-authentication-token-expiration"
REFUSAL = WriteRefusal(statuses=frozenset({403}))  # GitHub sends a sentence, never a code
RECIPE = CardRecipe(card_id="github", title="Code", source_label="GitHub (live)")
HEADERS = API_HEADERS
# "2026-12-31 23:59:59 UTC" or "2026-12-31 23:59:59 +0000"
_WHEN = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (UTC|[+-]\d{4})$")


def key_headers(key: SecretStr) -> dict[str, SecretStr]:
    """Where GitHub reads the token."""
    return {"Authorization": SecretStr(f"Bearer {key.get_secret_value()}")}


def token_ends(value: str | None) -> datetime | None:
    """The end date in GitHub's expiration header, or ``None`` (no header: the token never ends)."""
    match = _WHEN.fullmatch((value or "").strip())
    if match is None:
        return None
    zone = "+0000" if match.group(2) == "UTC" else match.group(2)
    try:
        return datetime.strptime(f"{match.group(1)} {zone}", "%Y-%m-%d %H:%M:%S %z").astimezone(UTC)
    except ValueError:
        return None


def repo_of(settings: ConnectSettings) -> str:
    """The ``repo`` setting (owner/name)."""
    repo = settings.get("repo")
    if not isinstance(repo, str):
        raise ValueError("GitHub needs the repository, written owner/name")
    return repo


class GitHubConnect:
    """GitHub's ``connect.py``. Implements the SDK's ``Connectable``."""

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """One repository the token can see, and when the token ends."""
        answer = await http.probe("GET", READ_PATH, params={"per_page": "1"}, body=None)
        return judge_read(answer.status, key_expires_at=token_ends(answer.header(EXPIRY_HEADER)))

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        """Each create on the chosen repository with {}, in turn: none can act; read-only tokens get 403."""
        paths = [fill_path(path, settings) for path in WRITE_PATHS]
        return await judge_writes(http, paths, REFUSAL)

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:
        """The chosen repository's issues, pull requests and newest build."""
        return await GitHubSource(http, repo_of(settings)).fetch(now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Code card."""
        if not isinstance(batch, RepoHealth):
            raise TypeError("GitHub fills the Code card from a repository's health only")
        return RECIPE


CONNECTABLE = GitHubConnect()
