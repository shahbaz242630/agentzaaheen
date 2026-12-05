"""Connecting Paddle from the dashboard: the key's proof and the Revenue card (F21 slice 3).

- **Read probe:** ``GET /subscriptions`` (one row), the list the card reads first.
- **Write probe: unavailable.** Paddle checks a request's content before its
  permissions: tried with a live read-only key (5 Dec 2026), ``POST /products``,
  ``/customers`` and ``/discounts`` with an empty or half-empty body all
  answered 400 ``bad_request``, exactly as a key that can write would. So no
  harmless write can tell the two apart, nothing is sent
  (:func:`~agentzaaheen.core.sdk.write_unverified`), and the key is connected
  only when the owner attests they made it with only the read permissions
  listed. The verdict, the connection and the audit say writes were not verified.
- **Reader:** the existing :class:`PaddleSource`, payments from the start of this month.
- **Cards:** the same Revenue and Clients cards the laptop's dashboard shows
  from its env key, both from the one read so they always agree on its age.
  The Clients card counts customers only, never who.

The key travels as ``Authorization: Bearer ...`` (:func:`key_headers`) with
:data:`API_VERSION_HEADER`; this module never sees it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from pydantic import SecretStr

from agentzaaheen.core.sdk import (
    CardRecipe,
    ConnectorBatch,
    ConnectSettings,
    JsonReader,
    ProbeHttp,
    ProbeResult,
    RevenueBatch,
    judge_read,
    vendor_code,
    write_unverified,
)
from agentzaaheen.plugins.connectors.paddle.adapter import API_VERSION_HEADER, PaddleSource
from agentzaaheen.plugins.connectors.paddle.mapping import SOURCE

READ_PATH = "/subscriptions"
RECIPE = CardRecipe(card_id="paddle", title="Revenue", source_label="Paddle (live)", currency="USD")
CLIENTS_RECIPE = CardRecipe(card_id="clients", title="Clients", source_label="Paddle (live)", kind="clients")
HEADERS = API_VERSION_HEADER


def key_headers(key: SecretStr) -> dict[str, SecretStr]:
    """Where Paddle reads the key."""
    return {"Authorization": SecretStr(f"Bearer {key.get_secret_value()}")}


class PaddleConnect:
    """Paddle's ``connect.py``. Implements the SDK's ``Connectable``."""

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """One subscription, read the way the card reads them."""
        answer = await http.probe("GET", READ_PATH, params={"per_page": "1"}, body=None)
        return judge_read(answer.status, vendor_code(answer.body, "error", "code"))

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """Nothing is sent: Paddle allows no harmless write probe (``write_probe: unavailable``)."""
        return write_unverified()

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:  # noqa: ARG002
        """Every subscription, this month's payments and every refund."""
        start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return await PaddleSource(http).fetch(payments_since=start, now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Revenue card (the first of the two :meth:`cards` names)."""
        if not isinstance(batch, RevenueBatch):
            raise TypeError("Paddle fills the Revenue card from a revenue batch only")
        return RECIPE

    def cards(self, batch: ConnectorBatch) -> Sequence[CardRecipe]:
        """The Revenue card, then the Clients card, both from the same read."""
        return (self.card(batch), CLIENTS_RECIPE)


CONNECTABLE = PaddleConnect()
