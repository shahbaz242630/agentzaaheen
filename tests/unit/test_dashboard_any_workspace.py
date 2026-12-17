"""Paddle and Stripe connected on the Customize page work for any workspace, not only ours (17 Dec).

A customer's own workspace (here a made-up "acme-bakery") gets live cards from a connection in
the vault, and the Customize page shows the connector as used there.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.live import LivePortfolio, Offer
from agentzaaheen.core.api.registry import Use, registry_page, uses_from_cards
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.sdk import RevenueBatch, RevenueRead
from agentzaaheen.plugins.connectors.paddle.connect import CLIENTS_RECIPE as PADDLE_CLIENTS
from agentzaaheen.plugins.connectors.paddle.connect import RECIPE as PADDLE_REVENUE
from agentzaaheen.plugins.connectors.stripe.connect import RECIPE as STRIPE_REVENUE
from tools import dashboard

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
PLUGINS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"
SHOP = "acme-bakery"  # a customer's workspace: no name of ours anywhere
OFFERS = (Offer("paddle", "Paddle", "paddle", "any"), Offer("stripe", "Stripe", "stripe", "any"))


def _board() -> LivePortfolio:
    """Our sample board, plus a customer's workspace with Paddle and Stripe connected in the vault."""
    board = LivePortfolio(
        SamplePortfolio(NOW), offers=OFFERS, names=lambda: {SHOP: "Acme Bakery"}, clock=lambda: NOW
    )
    paddle = RevenueBatch(source="paddle", fetched_at=NOW)
    stripe = RevenueRead(batch=RevenueBatch(source="stripe", fetched_at=NOW), no_payments_yet=True)
    board.show(SHOP, "paddle", (PADDLE_REVENUE, PADDLE_CLIENTS), paddle, read_at=NOW, schedule=HOUR)
    board.show(SHOP, "stripe", STRIPE_REVENUE, stripe, read_at=NOW, schedule=HOUR)
    return board


def test_a_customer_workspace_gets_live_paddle_and_stripe_cards() -> None:
    detail = _board().project(SHOP)
    assert detail is not None
    cards = {card.id: card for card in detail.cards}
    for card_id in ("paddle", "clients", "stripe"):
        assert cards[card_id].connected
        assert not cards[card_id].sample
        assert cards[card_id].freshness is Freshness.FRESH
    assert detail.project.live


def test_the_customize_page_shows_paddle_and_stripe_used_by_a_customer_workspace() -> None:
    board = _board()
    start = dashboard.wiring_for({})  # the start's lists: name only the flags' project
    assert SHOP not in uses_from_cards(board.project, start).get("paddle", {})  # the gap this closes
    uses = uses_from_cards(board.project, dashboard.wiring_now(start, board))
    assert uses["paddle"][SHOP] is Use.LIVE
    assert uses["stripe"][SHOP] is Use.LIVE
    page = registry_page(load_registry(PLUGINS), uses)
    paddle = next(c for c in page.connectors if c.id == "paddle")
    assert (SHOP, Use.LIVE) in [(u.project_id, u.status) for u in paddle.uses]


def test_the_start_lists_are_kept_and_a_workspace_is_not_listed_twice() -> None:
    board = _board()
    board.show("zaaheen", "paddle", PADDLE_REVENUE, RevenueBatch(source="paddle", fetched_at=NOW),
               read_at=NOW, schedule=HOUR)  # fmt: skip
    wired = dashboard.wiring_now({"paddle": ("paddle", ("zaaheen",)), "uptime": ("uptime", ("eva",))}, board)
    assert wired["paddle"] == ("paddle", ("zaaheen", SHOP))
    assert wired["stripe"] == ("stripe", (SHOP,))
    assert wired["uptime"] == ("uptime", ("eva",))


def test_without_a_live_board_the_start_lists_are_used_as_they_are() -> None:
    start = dashboard.wiring_for({})
    assert dashboard.wiring_now(start, SamplePortfolio(NOW)) == start
