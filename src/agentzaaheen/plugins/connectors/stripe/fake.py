"""An in-memory Stripe source for tests of anything that consumes revenue.

It passes the same contract suite as the real ``StripeSource``
(``tests/contract/test_stripe_source_contract.py``), so code tested against
it behaves the same against Stripe.
"""

from __future__ import annotations

from datetime import datetime

from agentzaaheen.core.sdk import Payment, Refund, RevenueBatch, SourceError, SourceErrorCode, Subscription
from agentzaaheen.plugins.connectors.stripe.adapter import StripeRead
from agentzaaheen.plugins.connectors.stripe.mapping import SOURCE


class FakeStripeSource:
    """Serves fixed shapes. Set ``fail_with`` to make the next fetches fail with that code."""

    def __init__(  # noqa: PLR0913  # every part of a read it can serve
        self,
        subscriptions: tuple[Subscription, ...] = (),
        payments: tuple[Payment, ...] = (),
        refunds: tuple[Refund, ...] = (),
        tax_unknown: frozenset[str] = frozenset(),
        *,
        last_payment: Payment | None = None,
        open_disputes: int | None = None,
    ) -> None:
        self.subscriptions = subscriptions
        self.payments = payments
        self.refunds = refunds
        self.tax_unknown = tax_unknown
        self.last_payment = last_payment
        self.open_disputes = open_disputes
        self.fail_with: SourceErrorCode | None = None
        self.calls: list[datetime | None] = []

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def fetch(self, *, payments_since: datetime | None, now: datetime) -> RevenueBatch:
        """The batch only, like the real source's ``fetch``."""
        return (await self.read(payments_since=payments_since, now=now)).batch

    async def read(self, *, payments_since: datetime | None, now: datetime) -> StripeRead:
        """Everything, with payments and refunds limited to those created at or after ``payments_since``."""
        self.calls.append(payments_since)
        if self.fail_with is not None:
            raise SourceError(self.fail_with, "the fake was told to fail")
        payments = tuple(
            p for p in self.payments if payments_since is None or p.occurred_at >= payments_since
        )
        refunds = tuple(r for r in self.refunds if payments_since is None or r.created_at >= payments_since)
        kept = {p.provider_id for p in payments} | {r.provider_id for r in refunds}
        batch = RevenueBatch(
            source=SOURCE,
            subscriptions=self.subscriptions,
            payments=payments,
            refunds=refunds,
            fetched_at=now,
        )
        return StripeRead(
            batch,
            self.tax_unknown & kept,
            last_payment=self.last_payment,
            no_payments_yet=not self.payments,
            open_disputes=self.open_disputes,
        )
