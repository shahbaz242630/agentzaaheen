"""Connecting RevenueCat from the dashboard: the key's proof and the Revenue card.

- **Key:** a V2 secret API key (``sk_...``) of one project. A developer key
  (``dk_...``) acts as its owner in every project they have, so it is refused
  with its own plain words (the manifest's ``key_refusals``), as is a Stripe key.
- **Setting:** ``project``, the RevenueCat project ID. The key cannot name its
  project without a second permission, and asking for it lets the key hold just
  one: ``charts_metrics:overview:read``.
- **Read probe:** ``GET /v2/projects/{project}/metrics/overview``, the card's own
  read, which needs exactly that permission.
- **Write probe: unavailable.** No GET says what a key may write. RevenueCat
  documents 403 for a missing permission and 400 or 422 for bad content, but not
  which it checks first, and we have had no real key to see it with. So nothing
  is sent (:func:`~agentzaaheen.core.sdk.write_unverified`), the connect screen
  says a read-only key is needed, and the key is connected only when the owner
  attests it has only the read permission listed.
- **Reader:** :class:`RevenueCatSource`, this month's totals.
- **Card:** the Revenue card (``core.api.revenue_totals``), what RevenueCat does
  not give shown as unknown.

The key travels as ``Authorization: Bearer ...`` (:func:`key_headers`); this
module never sees it.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import SecretStr

from agentzaaheen.core.sdk import (
    CardRecipe,
    ConnectorBatch,
    ConnectSettings,
    JsonReader,
    ProbeHttp,
    ProbeResult,
    RevenueTotals,
    fill_path,
    judge_read,
    vendor_code,
    write_unverified,
)
from agentzaaheen.plugins.connectors.revenuecat.adapter import OVERVIEW_PATH, RevenueCatSource
from agentzaaheen.plugins.connectors.revenuecat.mapping import SOURCE

READ_PATH = OVERVIEW_PATH  # the manifest's read_probe; {project} is the project ID setting
RECIPE = CardRecipe(card_id="revenuecat", title="Revenue", source_label="RevenueCat (live)")


def key_headers(key: SecretStr) -> dict[str, SecretStr]:
    """Where RevenueCat reads the key (its V2 API requires ``Bearer``)."""
    return {"Authorization": SecretStr(f"Bearer {key.get_secret_value()}")}


def project_of(settings: ConnectSettings) -> str:
    """The ``project`` setting (the RevenueCat project ID)."""
    project = settings.get("project")
    if not isinstance(project, str):
        raise ValueError("RevenueCat needs the project ID")
    return project


class RevenueCatConnect:
    """RevenueCat's ``connect.py``. Implements the SDK's ``Connectable``."""

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        """The chosen project's overview, read the way the card reads it."""
        answer = await http.probe("GET", fill_path(READ_PATH, settings), params={}, body=None)
        return judge_read(answer.status, vendor_code(answer.body, "type"))

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """Nothing is sent: no harmless write probe is known (``write_probe: unavailable``)."""
        return write_unverified()

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:
        """MRR, active subscriptions, trials and this month's revenue: totals only."""
        return await RevenueCatSource(http, project_of(settings)).fetch(now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Revenue card."""
        if not isinstance(batch, RevenueTotals):
            raise TypeError("RevenueCat fills the Revenue card from its totals only")
        return RECIPE


CONNECTABLE = RevenueCatConnect()
