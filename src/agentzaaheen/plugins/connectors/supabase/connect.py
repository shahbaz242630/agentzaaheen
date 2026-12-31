"""Connecting Supabase from the dashboard: the token's proof and the Backend card (F21 slice 3).

- **Key:** a scoped personal access token only (``sbp_fc...``); an unscoped
  token can do everything the account can, so its format is refused.
- **Read probe:** ``GET /v1/projects/{ref}``, the chosen project, the first
  read the card makes ("Project settings: Read only"). The ``ref`` setting is
  checked against its pattern before it is placed.
- **Write probe:** ``POST /v1/projects`` with an empty body. A project needs a
  name, an organization and a database password, so even a token that may
  create projects changes nothing: Supabase answers 400. A token without
  "Organization projects: Read and write" is refused first with 403. A scoped
  token holds a permission per area, so seven more creates follow
  (:data:`WRITE_PATHS`: organizations, and on the chosen project a database
  query, secrets, functions, a custom hostname, SSO providers, migrations), each
  with ``{}``, stopping at the first not refused; the core checks every one was
  refused. Verified 5 Dec 2026 with a real read-only token: 403 on every route.
- **Settings:** ``ref``, and ``unused``: services the project switched off on
  purpose (such as ``rest``), never asked about, so they never show as unhealthy.
- **Reader:** the existing :class:`SupabaseSource` for those settings.
- **Card:** the same Backend card the laptop's dashboard shows today.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import SecretStr

from agentzaaheen.core.sdk import (
    BackendHealth,
    BackendState,
    CardRecipe,
    ConnectorBatch,
    ConnectSettings,
    JsonReader,
    ProbeHttp,
    ProbeResult,
    WriteRefusal,
    fill_path,
    judge_read,
    judge_writes,
)
from agentzaaheen.plugins.connectors.supabase.adapter import API_HEADERS, SupabaseSource
from agentzaaheen.plugins.connectors.supabase.mapping import SOURCE

READ_PATH = "/v1/projects/{ref}"  # the manifest's read_probe; {ref} is the project ref setting
WRITE_PATH = "/v1/projects"  # the first write probe
# Exactly the manifest's write_probes, in its order, each POSTed with {}: a scoped token holds a permission
# per area, so each area it could write is tried; every route needs a field the empty body leaves out.
# Verified 5 Dec 2026 with a real read-only token: 403 on every route.
WRITE_PATHS = (
    WRITE_PATH,
    "/v1/organizations",
    "/v1/projects/{ref}/database/query",
    "/v1/projects/{ref}/secrets",
    "/v1/projects/{ref}/functions",
    "/v1/projects/{ref}/custom-hostname/initialize",
    "/v1/projects/{ref}/config/auth/sso/providers",
    "/v1/projects/{ref}/database/migrations",
)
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


def unused_of(settings: ConnectSettings) -> tuple[str, ...]:
    """The ``unused`` setting: services switched off on purpose (none if left out)."""
    unused = settings.get("unused", ())
    return (unused,) if isinstance(unused, str) else tuple(unused)


class SupabaseConnect:
    """Supabase's ``connect.py``. Implements the SDK's ``Connectable``."""

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        """The chosen project, read the way the card reads it first."""
        answer = await http.probe("GET", fill_path(READ_PATH, settings), params={}, body=None)
        return judge_read(answer.status)

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        """Each create with {}, in turn: nothing can be created; a read-only token gets 403 on every one."""
        paths = [fill_path(path, settings) for path in WRITE_PATHS]
        return await judge_writes(http, paths, REFUSAL)

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:
        """The chosen project's state, services, disk and the last day's API requests."""
        return await SupabaseSource(http, ref_of(settings), unused=unused_of(settings)).fetch(now=now)

    async def read_state(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> BackendState:
        """Only the chosen project's state (the SDK's ``QuickState``): one call, between full reads."""
        return await SupabaseSource(http, ref_of(settings)).state(now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Backend card."""
        if not isinstance(batch, BackendHealth):
            raise TypeError("Supabase fills the Backend card from a project's health only")
        return RECIPE


CONNECTABLE = SupabaseConnect()
