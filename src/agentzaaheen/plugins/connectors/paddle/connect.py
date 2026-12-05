"""Connecting Paddle from the dashboard: the key's proof and the Revenue card (F21 slice 3).

- **Read probe:** ``GET /subscriptions`` (one row), the list the card reads first.
- **Write probe:** ``POST /products`` with an empty body. A product needs a name
  and a tax category, so even a key that may create products changes nothing:
  Paddle answers 400 about the missing fields. A read-only key is refused
  first, with 403 and the error code ``forbidden``, the only answer accepted.
- **Reader:** the existing :class:`PaddleSource`, payments from the start of this month.
- **Card:** the same Revenue card the laptop's dashboard shows today.

The key travels as ``Authorization: Bearer ...`` (:func:`key_headers`) with
:data:`API_VERSION_HEADER`; this module never sees it.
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
    RevenueBatch,
    WriteRefusal,
    judge_read,
    judge_write,
    vendor_code,
)
from agentzaaheen.plugins.connectors.paddle.adapter import API_VERSION_HEADER, PaddleSource
from agentzaaheen.plugins.connectors.paddle.mapping import SOURCE

READ_PATH = "/subscriptions"
WRITE_PATH = "/products"
REFUSAL = WriteRefusal(statuses=frozenset({403}), codes=frozenset({"forbidden"}))
RECIPE = CardRecipe(card_id="paddle", title="Revenue", source_label="Paddle (live)", currency="USD")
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
        """A product with no name or tax category: nothing can be created, a read-only key gets 403."""
        answer = await http.probe("POST", WRITE_PATH, params={}, body={})
        return judge_write(answer.status, vendor_code(answer.body, "error", "code"), REFUSAL)

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:  # noqa: ARG002
        """Every subscription, this month's payments and every refund."""
        start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return await PaddleSource(http).fetch(payments_since=start, now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Revenue card."""
        if not isinstance(batch, RevenueBatch):
            raise TypeError("Paddle fills the Revenue card from a revenue batch only")
        return RECIPE


CONNECTABLE = PaddleConnect()
