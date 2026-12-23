"""RevenueCat connector: an app's subscription revenue, read-only and as totals only.

What it does:
    ``RevenueCatSource`` reads RevenueCat's overview metrics (MRR, active
    subscriptions, trials) and this month's revenue, with and without tax,
    through the ``JsonGetter`` the core hands it, and maps them to the SDK's
    ``RevenueTotals``. ``FakeRevenueCatSource`` serves fixed totals for tests.

    RevenueCat's API lists no project's subscriptions or payments: they can
    only be reached customer by customer. So this is a ``RevenueTotalsSource``,
    not a ``RevenueSource``, and failed payments and refunds stay "not known".

Public interface:
    ``RevenueCatSource``, ``FakeRevenueCatSource``, ``BASE_URL``,
    ``ALLOWED_HOSTS``, ``SOURCE``. Manifest: ``plugin.yaml`` next to this file;
    ``connect.py`` lets a customer connect it from the dashboard.

How to test:
    ``uv run pytest tests/unit/test_revenuecat_mapping.py tests/contract/test_revenuecat_source_contract.py``
    ``uv run pytest tests/contract/test_connect_revenuecat.py``
    (synthetic fixtures from the public API reference; no real network, and no real account tried yet).

Must never:
    Call anything but its two GET endpoints; read a customer, an app user ID or
    a transaction; hold or log the API key (the core's client carries it);
    show a total RevenueCat did not give as 0.
"""

from agentzaaheen.plugins.connectors.revenuecat.adapter import (
    ALLOWED_HOSTS,
    BASE_URL,
    RevenueCatSource,
)
from agentzaaheen.plugins.connectors.revenuecat.fake import FakeRevenueCatSource
from agentzaaheen.plugins.connectors.revenuecat.mapping import SOURCE

__all__ = [
    "ALLOWED_HOSTS",
    "BASE_URL",
    "SOURCE",
    "FakeRevenueCatSource",
    "RevenueCatSource",
]
