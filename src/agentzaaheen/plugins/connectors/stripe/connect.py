"""Connecting Stripe from the dashboard: the key's proof and the Revenue card (F21).

- **Key:** a restricted key only (``rk_live_...`` or ``rk_test_...``). A secret
  key (``sk_...``) can change everything in the account and is refused with
  its own plain words (the manifest's ``key_refusals``), as is a publishable
  key (``pk_...``), which cannot read anything we need.
- **Read probe:** ``GET /v1/subscriptions`` (one row), the list the card reads first.
- **Write probe:** ``POST /v1/products`` with no ``name``. A product needs a
  name, so even a key allowed to write products changes nothing: Stripe checks
  the key's permissions first, and a read-only restricted key gets 403 (seen
  on a real restricted key, 5 Dec 2026); a key that may write gets 400
  (``parameter_missing``), so it is refused as able to write.
- **Reader:** the existing :class:`StripeSource`, payments from the start of
  this month, with the last payment of any date and the open disputes.
- **Card:** the same Revenue card the dashboard's ``--stripe-key-env`` shows
  today (``core.api.revenue_read``): the usual one with subscriptions, this
  month's sales without.

The key travels as ``Authorization: Bearer ...`` (:func:`key_headers`) with the
pinned :data:`API_VERSION_HEADER`; this module never sees it.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import SecretStr

from agentzaaheen.core.sdk import (
    CardRecipe,
    ConnectorBatch,
    ConnectSettings,
    JsonReader,
    ProbeHttp,
    ProbeResult,
    RevenueRead,
    WriteRefusal,
    judge_read,
    judge_write,
    vendor_code,
)
from agentzaaheen.plugins.connectors.stripe.adapter import API_VERSION_HEADER, StripeSource
from agentzaaheen.plugins.connectors.stripe.mapping import SOURCE

READ_PATH = "/v1/subscriptions"
WRITE_PATH = "/v1/products"  # sent with no name: nothing can be created
REFUSAL = WriteRefusal(statuses=frozenset({403}))  # Stripe's permission refusal; no code is required
RECIPE = CardRecipe(card_id="stripe", title="Revenue", source_label="Stripe (live)")
HEADERS = API_VERSION_HEADER


def key_headers(key: SecretStr) -> dict[str, SecretStr]:
    """Where Stripe reads the key."""
    return {"Authorization": SecretStr(f"Bearer {key.get_secret_value()}")}


class StripeConnect:
    """Stripe's ``connect.py``. Implements the SDK's ``Connectable``."""

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """One subscription, read the way the card reads them."""
        answer = await http.probe("GET", READ_PATH, params={"limit": "1"}, body=None)
        return judge_read(answer.status, vendor_code(answer.body, "error", "code"))

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """A product with no name: never created; a read-only restricted key gets 403."""
        answer = await http.probe("POST", WRITE_PATH, params={}, body={})
        return judge_write(answer.status, vendor_code(answer.body, "error", "code"), REFUSAL)

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:  # noqa: ARG002
        """Every subscription, this month's payments and refunds, the last payment and open disputes."""
        start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return await StripeSource(http).read(payments_since=start, now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Revenue card."""
        if not isinstance(batch, RevenueRead):
            raise TypeError("Stripe fills the Revenue card from a Stripe read only")
        return RECIPE


CONNECTABLE = StripeConnect()
