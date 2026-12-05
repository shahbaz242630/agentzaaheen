"""Connecting uptime from the dashboard: no key, only the public addresses to watch (F21).

Uptime needs no key (``key_format: none``): it asks each address for its status
line, never the page. So connecting it is settings only:

- **Settings:** the addresses to watch (a page or a redirect counts as up) and,
  optionally, bare API addresses (any answer below 500 counts as up). Each must
  be ``https://`` and point to the public internet: the core checks every
  address before it is connected and again before each read, and pins the
  connection to the number it checked (``core.net.PublicStatusProbe``).
- **No probes:** there is no key to prove read-only; Windows Hello signs the
  settings instead, because they change what the system fetches.
- **Reader:** the existing :class:`UptimeSource`, through the status-only client
  the core hands it (a :class:`~agentzaaheen.core.sdk.StatusGetter`).
- **Card:** the same Uptime card the ``--uptime`` list shows today.
"""

from __future__ import annotations

from datetime import datetime

from agentzaaheen.core.sdk import (
    CardRecipe,
    ConnectorBatch,
    ConnectSettings,
    Expect,
    JsonReader,
    ProbeHttp,
    ProbeKind,
    ProbeResult,
    SiteRule,
    SourceError,
    SourceErrorCode,
    StatusGetter,
    UptimeReport,
    probe_failed,
)
from agentzaaheen.plugins.connectors.uptime.adapter import SOURCE, UptimeSource

SITES = "addresses"  # a page or a redirect counts as up
APIS = "api_addresses"  # any answer below 500 counts as up
RECIPE = CardRecipe(card_id="uptime", title="Uptime", source_label="Uptime (live)")
HEADERS: dict[str, str] = {}


def rules_of(settings: ConnectSettings) -> tuple[SiteRule, ...]:
    """Each address in the settings with its rule: sites first, then API addresses."""
    rules: list[SiteRule] = []
    for name, expect in ((SITES, Expect.OK), (APIS, Expect.ANSWER)):
        value = settings.get(name, ())
        for url in (value,) if isinstance(value, str) else value:
            rules.append(SiteRule(url=url, expect=expect))
    return tuple(rules)


class UptimeConnect:
    """Uptime's ``connect.py``. Implements the SDK's ``Connectable`` (with no key: no probes)."""

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """Never called: a connector with no key sends no probes."""
        return probe_failed(ProbeKind.READ, "connect.keyless")

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:  # noqa: ARG002
        """Never called: a connector with no key sends no probes."""
        return probe_failed(ProbeKind.WRITE, "connect.keyless")

    async def reader(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> ConnectorBatch:
        """Every address checked once, through the core's status-only client."""
        if not isinstance(http, StatusGetter):
            raise SourceError(SourceErrorCode.REFUSED, "uptime reads only through a status probe")
        rules = rules_of(settings)
        if not rules:
            raise SourceError(SourceErrorCode.REFUSED, "uptime has no address to watch")
        return await UptimeSource(http, rules).fetch(now=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        """The Uptime card."""
        if not isinstance(batch, UptimeReport):
            raise TypeError("uptime fills the Uptime card from an uptime report only")
        return RECIPE


CONNECTABLE = UptimeConnect()
