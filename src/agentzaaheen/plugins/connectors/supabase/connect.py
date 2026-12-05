"""Connecting Supabase from the dashboard: the token's proof and the Backend card (F21 slice 3).

- **Key:** a scoped personal access token only (``sbp_fc...``); an unscoped
  token can do everything the account can, so its format is refused.
- **Read probe:** ``GET /v1/projects``, which a scoped token with "Projects
  (account-wide): Read only" may call. (The card's own reads all carry the
  project's ref in the path, and probe routes must be plain paths.)
- **Write probe:** ``POST /v1/projects`` with an empty body. A project needs a
  name, an organization and a database password, so even a token that may
  create projects changes nothing: Supabase answers 400. A token without
  "Organization projects: Read and write" is refused first with 403.
- **Reader:** the existing :class:`SupabaseSource` for the ``ref`` setting.
- **Card:** the same Backend card the laptop's dashboard shows today.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import SecretStr

from agentzaaheen.core.sdk import (
    BackendHealth,
    CardRecipe,
    ConnectorBatch,
    ConnectSettings,
    JsonReader,
    ProbeHttp,
    ProbeResult,
    WriteRefusal,
    judge_read,
    judge_write,
)
from agentzaaheen.plugins.connectors.supabase.adapter import API_HEADERS, SupabaseSource
from agentzaaheen.plugins.connectors.supabase.mapping import SOURCE

READ_PATH = "/v1/projects"
WRITE_PATH = "/v1/projects"
REFUSAL = WriteRefusal(statuses=frozenset({403}))  # Supabase sends a sentence, never a code
RECIPE = CardRecipe(card_id="supabase", title="Backend", source_label="Supabase (live)")
HEADERS = API_HEADERS


def key_headers(key: SecretStr) -> dict[str, SecretStr]:
    """Where Supabase reads the token."""
    return {"Authorization": SecretStr(f"Bearer {key.get_secret_value()}")}


def ref_of(settings: ConnectSettings) -> str:
    """The ``ref`` setting (the project's 20-letter id)."""
    ref = settings.get("ref")
    if not isinstance(ref, str):
        raise ValueError("Supabase needs the project's ref")
    return ref


class SupabaseConnect:
    """Supabase's ``connect.py``. Implements the SDK's ``Connectable``."""

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """The projects the token can see."""
        answer = await http.probe("GET", READ_PATH, params={}, body=None)
        return judge_read(answer.status)

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """A project with no name: nothing can be created, a read-only token gets 403."""
        answer = await http.probe("POST", WRITE_PATH, params={}, body={})
        return judge_write(answer.status, None, REFUSAL)

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:
        """The chosen project's state, services, disk and the last day's API requests."""
        return await SupabaseSource(http, ref_of(settings)).fetch(now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Backend card."""
        if not isinstance(batch, BackendHealth):
            raise TypeError("Supabase fills the Backend card from a project's health only")
        return RECIPE


CONNECTABLE = SupabaseConnect()
