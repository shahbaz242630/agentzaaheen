"""An answer says which tool each number came from and what a change started from, for every agent.

Every name and number is made up; the shapes follow real answers of 22 and 23 Dec 2026.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from agentzaaheen.core.runner import number_sources
from agentzaaheen.core.runner.door import ToolAnswer, wrapped
from agentzaaheen.core.runner.tool_loop import messages_for
from agentzaaheen.core.sdk import ToolSpec
from tests.unit.test_agent_quality import RESEARCH
from tests.unit.test_source_prices import Door, run

READ = ("shop.read", "host.read", "findings.read")


@pytest.mark.parametrize(
    ("body", "missing"),
    [
        ("Sales are at USD 40.00 with 8 customers.", 1),
        ("Sales are at USD 40.00 with 8 customers (Shop).", 0),
        ("Sales are at USD 40.00 (shop.read).\n\nDisk use is 16%.", 1),
        ("### Shop\n\n- Sales: 40\n- Customers: 8", 0),
        ("From Shop:\n- Sales: 40\n\nHost:\n- Disk: 16%", 0),
        ("### Shop\n- Sales: 40\n### Other\n- Disk: 16%", 1),
        ("The team reported 3 trends on 22 December.", 0),
        ("Sales are at 40. The team saw nothing new.", 1),  # the team speaks for its own words only
        ("Sales are at 40 (Shop). The team saw 3 trends.", 0),
        ("Plans start at $20 [1].", 0),  # a web claim: its source number says it
        ("Stable since 2026-12-03, over the last 30 days, at 08:10 on Dec 22, 2026.", 0),
        ("Updates `lib@12` to v4.39.7 for #319.", 0),
        ("1. Nothing changed.", 0),
    ],
)
def test_a_line_with_figures_names_the_place_it_came_from(body: str, missing: int) -> None:
    assert number_sources.unplaced(body, READ) == missing


def test_one_place_read_leaves_nothing_to_mix_up() -> None:
    assert number_sources.unplaced("Sales are at 40.", ("shop.read", "shop.read")) == 0
    assert number_sources.faults(["Up 20%."], ("web.search", "web.read")) == (False, False)


def test_a_custom_server_is_named_by_its_own_name() -> None:
    assert number_sources.places(("mcp.stock_room.count", "shop.read")) == ("stock_room", "shop")
    read = ("mcp.stock_room.count", "shop.read")
    assert number_sources.unplaced("There are 9 left (stock room).", read) == 0


@pytest.mark.parametrize(
    ("body", "missing"),
    [
        ("Recurring revenue is USD 40.00 (Stripe).", 0),
        ("### Paddle\n- Recurring revenue: 40", 0),
        ("Recurring revenue is USD 40.00.", 1),  # an everyday word, not a source
        ("Recurring revenue is USD 40.00 (revenue).", 1),
        ("Recurring revenue is USD 40.00 (payment service).", 1),
        ("No payment service is connected.", 0),
    ],
)
def test_revenue_names_the_payment_service_it_came_from(body: str, missing: int) -> None:
    read = ("revenue.read", "shop.read")
    assert number_sources.unplaced(body, read) == missing
    asked = number_sources.ask((True, False), read)
    assert "(the payment service revenue.read named, like Paddle), (shop)" in asked


def test_a_custom_server_called_revenue_is_not_the_payment_services() -> None:
    read = ("mcp.revenue.count", "shop.read")
    assert number_sources.places(read) == ("revenue", "shop")
    assert number_sources.unplaced("There are 9 (revenue).", read) == 0


@pytest.mark.parametrize(
    ("body", "missing"),
    [
        ("Stable at USD 40.00, a 100% increase from the start of the period on 2026-12-01.", 1),
        ("A 100% increase from 2026-12-01, when sales were USD 20.00.", 0),
        ("Sales went from USD 20.00 to USD 40.00. That is a 100% increase.", 0),
        ("Sales grew by 100% (4 → 8).", 0),
        ("Sales are up 100%.", 1),
        ("A 100% increase. Tax went from 0 to 4.", 1),  # the next sentence's start is another number's
        ("Customers doubled.", 1),
        ("Disk use is 16%.", 0),
        ("The market grew by 20% [1].", 0),
        ("Nothing changed.", 0),
    ],
)
def test_a_change_gives_the_number_it_started_from(body: str, missing: int) -> None:
    assert number_sources.unstarted_changes(body) == missing


# ---- a whole run ----------------------------------------------------------------------------------


def _spec(name: str) -> ToolSpec:
    return next(iter(RESEARCH.values())).model_copy(update={"name": name})


class TwoPlaces(Door):
    """A made-up workspace with two tools of its own."""

    tools = (_spec("shop.read"), _spec("host.read"))

    async def use(self, tool: str, args: Mapping[str, object], *, target: object = None) -> ToolAnswer:
        return ToolAnswer(allowed=True, text=wrapped(f"tool:{tool}", "sales 20 then 40, disk 16%"))


LOOK = tuple(f"```tool\nname: {t}\nargs: {{}}\n```" for t in ("shop.read", "host.read"))
BARE = "```answer\ntitle: Sales\nsources: none\nSales are at 40, a 100% increase.\n```"
FULL = "```answer\ntitle: Sales\nsources: none\nSales went from 20 to 40, a 100% increase (Shop).\n```"


def test_an_answer_that_leaves_it_out_goes_back_once_and_then_says_so() -> None:
    found, model = run((*LOOK, BARE, FULL), TwoPlaces())
    assert "(shop), (host)" in model.told[3]
    assert "the number it started from" in model.told[3]
    assert "Some numbers" not in found.findings[0].body
    assert "A change is given" not in found.findings[0].body

    found, model = run((*LOOK, BARE, BARE), TwoPlaces())  # never a third time: notes instead
    assert len(model.told) == 4
    assert "(Some numbers do not say which source they came from.)" in found.findings[0].body
    assert "(A change is given without the number it started from.)" in found.findings[0].body


def test_a_full_answer_is_not_sent_back() -> None:
    _, model = run((*LOOK, FULL), TwoPlaces())
    assert len(model.told) == 3


def test_every_agent_is_told_the_rule() -> None:
    system = messages_for({}, (), "x")[0]["content"]
    assert "a line with numbers that have no web link ends with the place they came from" in system
    assert "started from and the number it is now" in system


def test_an_uptime_is_no_change() -> None:
    assert number_sources.unstarted_changes("Up 99.91% over 28 days (targets).") == 0
    assert number_sources.unstarted_changes("Visits are up 20% over 28 days.") == 1
    assert number_sources.unstarted_changes("Sales are up 95% this week.") == 1


def test_the_project_brief_is_a_place() -> None:
    line = "Teapot Vault costs USD 5 a month (project brief)."
    assert number_sources.unplaced(line, ["web.read", "findings.read"]) == 0
    assert number_sources.unplaced("Teapot Vault costs USD 5 a month.", ["web.read", "findings.read"]) == 1
