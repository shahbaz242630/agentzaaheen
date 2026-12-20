"""Connecting Healthchecks from the dashboard: the key's proof and the Heartbeats card (F21 slice 3).

- **Key:** a read-only project key only (``hcr_`` and 28 letters or digits);
  a read-write key (``hcw_``) is refused by its format.
- **Which checks:** one Healthchecks project often holds checks for several
  products. Every check is read, and the core works out which belong to this
  project (``core.sdk.shared``): one the owner assigned to it, one tagged with
  its tag, or one whose short name or name is the project's. Its tag is the
  project's slug, with no setting at all; the optional ``tag`` setting gives
  another one (part of the connection's settings, so Windows Hello signs it).
- **Read probe:** ``GET /api/v3/checks/``, the one read the card uses.
- **Write probe:** ``POST /api/v3/checks/`` with ``{"timeout": "never"}``.
  Every field of a new check is optional, so an empty body would create one
  with a key that can write. Instead the body gives a timeout that is not a
  number: Healthchecks checks the key first (a read-only key gets 401, "wrong
  api key"), then checks the body's fields before anything else, so a key that
  can write gets 400 and nothing is created (not even when the project is
  full, which would answer 403 later on).

  A 401 is also what a wrong key gets; the read probe must pass first, so a
  wrong key is never accepted.
- **Reader:** the existing :class:`HealthchecksSource`; :meth:`HealthchecksConnect.shared_read` (the
  SDK's ``SharedSource``) is what the core reads it with.
- **Card:** the Heartbeats card (up, down and late checks).
"""

from __future__ import annotations

from datetime import datetime

from pydantic import SecretStr

from agentzaaheen.core.sdk import (
    CardRecipe,
    ConnectorBatch,
    ConnectSettings,
    HeartbeatReport,
    JsonReader,
    ProbeHttp,
    ProbeResult,
    SharedRead,
    WriteRefusal,
    judge_read,
    judge_write,
)
from agentzaaheen.plugins.connectors.healthchecks.adapter import (
    API_HEADERS,
    CHECKS_PATH,
    KEY_HEADER,
    SOURCE,
    HealthchecksSource,
)

READ_PATH = CHECKS_PATH
WRITE_PATH = CHECKS_PATH
# Fails the field check, which comes after the key check and before anything is looked up or saved.
WRITE_BODY: dict[str, object] = {"timeout": "never"}
REFUSAL = WriteRefusal(statuses=frozenset({401}))  # Healthchecks sends a sentence, never a code
RECIPE = CardRecipe(card_id="heartbeats", title="Heartbeats", source_label="Healthchecks")
HEADERS = API_HEADERS


def key_headers(key: SecretStr) -> dict[str, SecretStr]:
    """Where Healthchecks reads the key."""
    return {KEY_HEADER: key}


def chosen_tag(settings: ConnectSettings) -> str | None:
    """The connection's own tag, if it set one (the core checked its shape against the manifest's pattern)."""
    tag = settings.get("tag")
    return tag if isinstance(tag, str) and tag else None


class HealthchecksConnect:
    """Healthchecks' ``connect.py``. Implements the SDK's ``Connectable`` and ``SharedSource``."""

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """Every check of the key's project."""
        answer = await http.probe("GET", READ_PATH, params={}, body=None)
        return judge_read(answer.status)

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """A check whose timeout is not a number: never saved, a read-only key gets 401."""
        answer = await http.probe("POST", WRITE_PATH, params={}, body=WRITE_BODY)
        return judge_write(answer.status, None, REFUSAL)

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:
        """Every check's slug, status and last ping (only the checks with the tag, if one is set).

        The core reads through :meth:`shared_read` instead, so each project sees only its own checks.
        """
        return await HealthchecksSource(http, tag=chosen_tag(settings)).fetch(now=now)

    def tag_of(self, settings: ConnectSettings) -> str | None:
        """The tag this connection set for its project (``None``: the project's slug is its tag)."""
        return chosen_tag(settings)

    async def shared_read(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> SharedRead:  # noqa: ARG002
        """Every check of the project, read once, for the core to share out between the workspaces."""
        return await HealthchecksSource(http).shared(now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Heartbeats card."""
        if not isinstance(batch, HeartbeatReport):
            raise TypeError("Healthchecks fills the Heartbeats card from a heartbeat report only")
        return RECIPE


CONNECTABLE = HealthchecksConnect()
