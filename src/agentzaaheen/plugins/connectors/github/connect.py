"""Connecting GitHub from the dashboard: the token's proof and the Code card (F21 slice 3).

- **Key:** a fine-grained token (``github_pat_...``) only; a classic token
  (``ghp_...``) carries broad scopes and is refused by its format.
- **Read probe:** ``GET /user/repos`` (one repository), which any working
  fine-grained token may call. GitHub says when the token ends in the
  ``github-authentication-token-expiration`` header; that date is kept.
- **Write probe:** ``POST /user/repos`` with an empty body. A repository needs
  a name, so even a token that may create one changes nothing: GitHub answers
  422. A token without write access is refused first with 403.

  The probe routes must be plain paths (no repository in them), so this probe
  shows the token cannot create repositories (Administration: write); it cannot
  show the token lacks Contents or Issues write on the chosen repository. A
  route built from the ``repo`` setting (``POST /repos/{owner}/{repo}/git/blobs``)
  would; that needs the connect contract to allow setting placeholders.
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
    judge_read,
    judge_write,
)
from agentzaaheen.plugins.connectors.github.adapter import API_HEADERS, GitHubSource
from agentzaaheen.plugins.connectors.github.mapping import SOURCE

READ_PATH = "/user/repos"
WRITE_PATH = "/user/repos"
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

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """A repository with no name: nothing can be created, a read-only token gets 403."""
        answer = await http.probe("POST", WRITE_PATH, params={}, body={})
        return judge_write(answer.status, None, REFUSAL)

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:
        """The chosen repository's issues, pull requests and newest build."""
        return await GitHubSource(http, repo_of(settings)).fetch(now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Code card."""
        if not isinstance(batch, RepoHealth):
            raise TypeError("GitHub fills the Code card from a repository's health only")
        return RECIPE


CONNECTABLE = GitHubConnect()
