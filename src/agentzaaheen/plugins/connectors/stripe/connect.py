"""Connecting Stripe from the dashboard: the key's proof and the Revenue card (F21).

- **Key:** a restricted key only (``rk_live_...`` or ``rk_test_...``). A secret
  key (``sk_...``) can change everything in the account and is refused with
  its own plain words (the manifest's ``key_refusals``), as is a publishable
  key (``pk_...``), which cannot read anything we need.
- **Read probe:** ``GET /v1/subscriptions`` (one row), the list the card reads first.
- **Write probes:** a restricted key holds a permission per resource, so one
  refused write proves nothing about the rest. Sixteen creates
  (:data:`WRITE_PATHS`) are each sent with an empty body, one by one, stopping
  at the first not refused. Every one needs a field the empty body leaves out,
  so none can act. Verified on 5 Dec 2026 with a real read-only key: 403 on
  every route. A key that may write one of them gets 400 (``parameter_missing``)
  there and is refused as able to write. The core holds the result to "every
  route refused" (``core.policy.connections``), and the daily re-check runs
  them all again.
- **And the owner's word** (``attest: required``): some writes cannot be probed
  safely. Refunds are checked for their fields before permissions (400 even for
  a read-only key), and an empty body could really create a customer, a setup
  intent or a checkout session. So the key is accepted only if every probe was
  refused **and** the owner attests they made it with Read permissions only, no
  Write anywhere; the verdict and the audit say which was proven and which attested.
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
    judge_writes,
    vendor_code,
)
from agentzaaheen.plugins.connectors.stripe.adapter import API_VERSION_HEADER, StripeSource
from agentzaaheen.plugins.connectors.stripe.mapping import SOURCE

READ_PATH = "/v1/subscriptions"
# Exactly the manifest's write_probes, in its order: routes with no id, each needing a field an empty body
# leaves out. Verified 5 Dec 2026 with a real read-only key: 403 on every route.
WRITE_PATHS = (
    "/v1/products",
    "/v1/payment_intents",
    "/v1/charges",
    "/v1/subscriptions",
    "/v1/invoices",
    "/v1/payouts",
    "/v1/transfers",
    "/v1/coupons",
    "/v1/prices",
    "/v1/webhook_endpoints",
    "/v1/payment_links",
    "/v1/invoiceitems",
    "/v1/promotion_codes",
    "/v1/tax_rates",
    "/v1/plans",
    "/v1/topups",
)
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
        """Each create with an empty body, one by one; stops at the first not refused (403)."""
        return await judge_writes(http, WRITE_PATHS, REFUSAL, code_at=("error", "code"))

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
