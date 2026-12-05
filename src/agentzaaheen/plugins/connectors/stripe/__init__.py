"""Stripe connector: read-only subscriptions, payments and refunds (METRICS §3: Zaaheen's coaching app).

What it does:
    ``StripeSource`` lists subscriptions, charges, refunds and disputes through
    the ``JsonGetter`` the core hands it, and maps them to the SDK's
    ``Subscription``, ``Payment`` and ``Refund``. Its ``read`` also names the
    rows whose tax Stripe did not say exactly, the newest succeeded payment of
    any date, and how many disputes are open. ``FakeStripeSource`` serves
    fixed shapes for tests.

Public interface:
    ``StripeSource``, ``StripeRead``, ``FakeStripeSource``, ``LIVE_BASE_URL``,
    ``ALLOWED_HOSTS``, ``API_VERSION_HEADER``, ``SOURCE``. Manifest:
    ``plugin.yaml`` next to this file; ``connect.py`` lets a customer connect
    it from the dashboard with a restricted, read-only key (F21).

How to test:
    ``uv run pytest tests/unit/test_stripe_mapping.py tests/contract/test_stripe_source_contract.py``
    (synthetic fixtures; no real network).

Must never:
    Call anything but the four GET list endpoints; read names, emails,
    addresses, card or billing details; hold or log the API key (the core's
    client carries it); guess an amount or a tax it cannot work out exactly.
"""

from agentzaaheen.plugins.connectors.stripe.adapter import (
    ALLOWED_HOSTS,
    API_VERSION_HEADER,
    LIVE_BASE_URL,
    StripeRead,
    StripeSource,
)
from agentzaaheen.plugins.connectors.stripe.fake import FakeStripeSource
from agentzaaheen.plugins.connectors.stripe.mapping import SOURCE

__all__ = [
    "ALLOWED_HOSTS",
    "API_VERSION_HEADER",
    "LIVE_BASE_URL",
    "SOURCE",
    "FakeStripeSource",
    "StripeRead",
    "StripeSource",
]
