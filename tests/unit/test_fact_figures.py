"""Which figures of a quote the Board's own version may use: only code's own, and versions (2 Jan 2027)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from agentzaaheen.core.api.backend import backend_card
from agentzaaheen.core.api.uptime import uptime_card
from agentzaaheen.core.api.views import Card
from agentzaaheen.core.runner.board_fix import Material, version_fault
from agentzaaheen.core.runner.today_facts import BoardFacts, board_facts
from agentzaaheen.core.sdk.code_review import OpenPull, OpenPulls
from agentzaaheen.core.sdk.fact_figures import quoted_figures
from agentzaaheen.core.sdk.fact_sheet import Fact, FactState, QuoteKind, Section, quote_of
from tests.unit import test_api_clients, test_api_slo_card, test_supabase, test_uptime
from tests.unit.test_fact_sections import DAY, NOW, card, count, sheet

NO_RESULT = Material("The result.", (), (), ("supabase.read",))
ALL = [section.value for section in Section]


def quoted(kind: QuoteKind, text: str, *, value: str | None = "7") -> tuple[str, ...]:
    return quoted_figures(
        Fact(id="numbers.x", section=Section.NUMBERS, state=FactState.KNOWN, says="It was read.",
             source="Basement", read_at=datetime(2026, 12, 31, tzinfo=UTC), value=value,
             quotes=(quote_of(kind, text, lambda _: False),))
    )  # fmt: skip


def real_cards() -> list[Card]:
    """Each card whose numbers have a detail with a figure, as its own code makes it."""
    return [
        backend_card(
            test_supabase.health(), source_label="S", schedule=test_supabase.HOUR, now=test_supabase.NOW
        ),
        uptime_card(
            test_uptime.report(test_uptime.check(test_uptime.SITE, 200)),
            schedule=test_uptime.HOUR,
            now=test_uptime.NOW,
        ),
        test_api_slo_card.card(400, 400, 28 * 24 + 1),
        test_api_slo_card.card(0, 60, 72),  # the budget is spent
        test_api_clients.card(),
    ]


def test_every_detail_our_cards_write_with_a_figure_is_known_as_ours() -> None:
    """Changed the words of a card's detail? Then its shape in fact_figures changes too."""
    details = [m.detail for c in real_cards() for m in c.metrics if m.detail]
    with_figures = [d for d in details if any(c.isdigit() for c in d)]
    assert len(with_figures) >= 8
    for detail in [*with_figures, "31 Dec 2026 (UTC)"]:
        assert quoted(QuoteKind.DETAIL, detail) == (detail,)


@pytest.mark.parametrize(
    "text",
    [
        "release-9999", "of-9999-users", "9999, latest run of each workflow", "of 9999 users",
        "of 5 services, 9999 users", "9999 of 5 services",
    ],
)  # fmt: skip
def test_any_other_detail_gives_no_figure(text: str) -> None:
    assert quoted(QuoteKind.DETAIL, text) == ()


def test_a_detail_counts_only_beside_a_number_and_no_other_quote_has_one() -> None:
    assert quoted(QuoteKind.DETAIL, "of 5 services", value=None) == ()
    for kind in QuoteKind:
        if kind is not QuoteKind.DETAIL:
            assert quoted(kind, "of 5 services") == ()


@pytest.mark.parametrize(
    ("title", "versions"),
    [
        ("Bump kettle from 2.3.1 to v2.3.4.", ("2.3.1", "2.3.4")),
        ("We have 9999 users, 50% more, USD 12.50 each since 2026-12-01", ()),
        ("Revenue is 1.200.000 now", ()),
        ("Since 31.12.2026", ()),
        ("x4.1.1y and 4.1.1.1.1", ()),
    ],
)
def test_a_title_gives_its_versions_and_nothing_else(title: str, versions: tuple[str, ...]) -> None:
    assert quoted(QuoteKind.TITLE, title) == versions
    assert quoted(QuoteKind.FILE, title) == ()


# ---- the Board's own version, with a sheet made by the real builders


def facts() -> BoardFacts:
    pulls = OpenPulls(repo="o/g", listed=(
        OpenPull(number=7, title="Bump kettle from 2.3.1 to 2.3.4", draft=False, updated=date(2026, 10, 5)),
        OpenPull(number=8, title="We have 9999 users since 2025-02-03", draft=False, updated=DAY),
    ), more=False)  # fmt: skip
    numbers = [
        count("Up", 2, "of 2 addresses"), count("Disk", 41, "of 6.4 GB"),
        count("Budget", 44, "about 1 h 30 min of 3 h 21 min"),
        count("Checks", 99, "of 50,000 checks; target 99.50%"),
    ]  # fmt: skip
    return board_facts(sheet([card("basement", metrics=numbers)], pulls=pulls), began=NOW, given=ALL)


def fault(body: str, sheet_facts: BoardFacts | None) -> str | None:
    return version_fault("Report", body, NO_RESULT, "Report.", sheet_facts)


HONEST = [
    "Disk is at 41 of 6.4 GB.",
    "The target is 99.5% over 50000 checks.",
    "1 h 30 min of 3 h 21 min are left.",
    "Pull request #7 (2.3.1 to 2.3.4) was last updated 2026-10-05, or 5 Oct 2026.",
    "As of 2026-12-31 16:00 UTC.",
]
INVENTED = [
    "It has 9999 users.",  # a person's words
    "Since 2025-02-03.",  # a date a person wrote
    "The price is USD 49.",
    "The target is 99.9%.",
    "Last updated 2026-10-31.",  # made from the parts of two known dates
    "As of 16:10 UTC.",
    "The commit is 4abc12d.",
]


@pytest.mark.parametrize("body", HONEST)
def test_an_honest_version_takes_every_figure_code_showed(body: str) -> None:
    assert fault(body, facts()) is None
    assert fault(body, None) == "new_number"
    assert fault(body, facts().unsent()) == "new_number"  # the Board was not sent them


@pytest.mark.parametrize("body", INVENTED)
def test_an_invented_figure_is_still_refused(body: str) -> None:
    assert fault(body, facts()) == "new_number"
