"""What each role sees of a sheet: its own sections, within a hard size, people's words fenced."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.sdk.fact_sheet import Earlier, Fact, FactSheet, FactState, QuoteKind, Section, quote_of
from agentzaaheen.core.sdk.fact_view import (
    ALL_SECTIONS,
    BOARD_BYTES,
    DEFAULT_SECTIONS,
    PUBLIC_FILES,
    PUBLIC_HEAD,
    PUBLIC_PLANNED,
    PUBLIC_UNSURE,
    ROLE_BYTES,
    ROLE_SECTIONS,
    board_view,
    public_view,
    role_view,
    sections_for,
    view,
)

NOW = datetime(2026, 12, 31, 16, 0, tzinfo=UTC)
STARTERS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins" / "roles"
CHANGES, HEALTH, NUMBERS, CONNECTED, OPEN = ALL_SECTIONS


def fact(name: str, says: str = "It was read.", *quoted: str, **more: Any) -> Fact:
    fields = {"id": name, "section": Section(name.partition(".")[0]), "state": FactState.KNOWN,
              "says": says, "source": "Checks", "read_at": NOW,
              "quotes": tuple(quote_of(QuoteKind.TITLE, q, lambda _t: False) for q in quoted)}  # fmt: skip
    return Fact(**(fields | more))


def unknown(name: str, says: str = "It is not known.") -> Fact:
    return fact(name, says, state=FactState.UNKNOWN, reason="net.timeout", weight=0)


def sheet(*facts: Fact) -> FactSheet:
    return FactSheet(project="garden", day=NOW.date(), made_at=NOW, facts=facts)


# ---- who sees what


def test_a_roles_own_card_decides_first() -> None:
    card = "| **Tools** | revenue.read |\n| **Fact sheet** | Open work, `health`, tea |\n"
    assert sections_for("anything", tools={"revenue.read"}, card=card) == (HEALTH, OPEN)
    assert sections_for("board-reviewer", card="| **Fact sheet** | none |") == ()
    assert sections_for("anything", card="| **Fact sheet** | all |") == ALL_SECTIONS
    assert sections_for("board-reviewer", card="| **Fact sheet** | tea |") == ROLE_SECTIONS["board-reviewer"]


@pytest.mark.parametrize(
    ("row", "odd"),
    [
        ("| **Fact sheet** | changes |", 0),
        ("| **Fact sheet** | changes, tea, milk |", 2),
        ("| **Fact shet** | changes |", 1),
        ("| **Factsheet** | changes |", 1),
        ("| **Facts** | many |", 0),
        ("| **Tools** | web.read |", 0),
    ],
)
def test_a_misspelt_row_is_logged_without_its_words(
    row: str, odd: int, capsys: pytest.CaptureFixture[str]
) -> None:
    sections_for("till-keeper", card=row)
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [line["count"] for line in lines] == ([odd] if odd else [])
    assert not any("tea" in line["what"] for line in lines)


# ---- the public-safe view


def secretive() -> FactSheet:
    return sheet(
        fact("changes.pull.7", "Pull request #7 was merged.", "Seeds are live"),
        fact("changes.file.a", "A page was added.", "src/pages/a.tsx"),
        fact("changes.planned.b", "An item went live.", "Seed swap"),
        fact("health.all", "The shop is down.", weight=0),
        fact("numbers.a.b", "Trials", value="9", amount=9, unit="count"),
    )


@pytest.mark.parametrize("role", ["content-writer", "research-competitors", "a-customers-own"])
def test_a_role_that_works_on_the_web_is_given_nothing_internal(role: str) -> None:
    seen = role_view(secretive(), role, tools={"web.search", "folder.search"}, card="", now=NOW)
    assert (seen.public, seen.people) == (True, "")
    assert set(seen.ours.splitlines()) <= {PUBLIC_HEAD, PUBLIC_UNSURE, PUBLIC_FILES, PUBLIC_PLANNED}
    assert not re.search(r"\d", seen.ours)
    for word in ("Seed", "src/", "down", "Trials", "Checks", "pull"):
        assert word not in seen.ours


def test_the_public_view_says_only_what_it_has_grounds_for() -> None:
    quiet = public_view(sheet(fact("changes.main", "Nothing changed.")))
    assert quiet.text == PUBLIC_HEAD  # it never says that nothing changed
    assert PUBLIC_UNSURE in public_view(sheet()).text
    assert PUBLIC_UNSURE in public_view(sheet(unknown("changes.main"))).text


def test_a_card_chooses_between_the_public_view_and_its_own_sections() -> None:
    web = {"web.search"}
    own = role_view(secretive(), "x", tools=web, card="| **Fact sheet** | numbers |", now=NOW)
    assert (own.public, "Trials: 9" in own.ours) == (False, True)  # then its web tools have to be closed
    assert role_view(secretive(), "x", tools=(), card="| **Fact sheet** | public |", now=NOW).public


def test_a_customers_own_role_is_given_what_its_tools_are_about() -> None:
    assert sections_for("till-keeper", tools={"revenue.read", "folder.search"}) == (NUMBERS,)


def test_a_role_nobody_described_is_not_given_the_numbers() -> None:
    assert sections_for("stranger") == DEFAULT_SECTIONS == (CHANGES, CONNECTED)
    assert sections_for("stranger", tools={"mcp.made_up.search"}) == DEFAULT_SECTIONS


def test_every_starter_role_has_its_part() -> None:
    packs = {p.id: p for p in load_roles(STARTERS).packs}
    given = {i: sections_for(i, tools=p.tools, card=p.files["ROLE.md"]) for i, p in packs.items()}
    assert set(ROLE_SECTIONS) <= set(packs)  # no name of a role that is gone
    assert given == {
        "analytics": (CHANGES, HEALTH, NUMBERS, OPEN),
        "board-reviewer": ALL_SECTIONS,
        "code-reviewer": (CHANGES, OPEN),
        "content-writer": (),  # the public-safe view
        "cost-watcher": (HEALTH, NUMBERS),
        "developer": (CHANGES, OPEN),
        "head-of-operations": ALL_SECTIONS,
        "monitoring": (HEALTH, NUMBERS),
        "research-competitors": (),
        "revenue-tracker": (NUMBERS,),
        "support-triage": (CHANGES, HEALTH),
    }


# ---- what it says


def test_our_words_and_peoples_words_are_apart() -> None:
    facts = (fact("changes.pull.7", "Pull request #7 was merged.", "Seeds are live"),
             fact("changes.file.a", "A page was added.", "src/pages/a.tsx", source="GitHub"),
             fact("open.pulls", "No pull request is open."))  # fmt: skip
    seen = role_view(sheet(*facts), "code-reviewer", tools={"github.read"}, card="", now=NOW)
    assert "- Pull request #7 was merged. [title T1; Checks]" in seen.ours
    assert "Seeds" not in seen.ours
    assert seen.people == "T1: Seeds are live\nT2: src/pages/a.tsx"
    assert seen.text.count("<untrusted") == 1
    assert seen.text.endswith("</untrusted>")
    assert "does not mean live for users" in seen.ours
    assert seen.left_out == 0


def test_states_values_and_times_are_said_in_front() -> None:
    at = datetime(2026, 12, 30, 18, 43, tzinfo=UTC)
    before = Earlier(day=date(2026, 12, 30), read_at=at, value="8", amount=8)
    old = NOW - timedelta(days=2)
    facts = (
        fact("numbers.a.b", "Trials", value="9", amount=9, unit="count", earlier=before),
        unknown("numbers.a.c", "MRR: not known."),
        fact("numbers.a.d", "Nothing.", state=FactState.NOT_SET_UP, source="Agent Zaaheen"),
        fact(
            "numbers.a.e", "Disk", state=FactState.STALE, reason="freshness.stale", value="81%", read_at=old
        ),
    )
    ours = view(sheet(*facts), [NUMBERS], now=NOW).ours
    assert "- Trials: 9 (was 8 at 2026-12-30 18:43 UTC) [Checks]" in ours
    assert (
        f"Numbers, collected {sheet(*facts).day.isoformat()}:\n" in ours
    )  # never to be told under the earlier day
    assert "- NOT KNOWN: MRR: not known. [Checks]" in ours
    assert "- NOT SET UP: Nothing.\n" in ours
    assert "- OLD, not how it is now: Disk: 81% [Checks; read 2026-12-29 16:00 UTC]" in ours


def test_a_fact_ages_after_the_sheet_was_made() -> None:
    fine = sheet(fact("health.all", "Nothing needs a look."), fact("changes.main", "Nothing changed."))
    soon = view(fine, [HEALTH], now=NOW + timedelta(hours=1)).ours
    assert "- Nothing needs a look." in soon
    late = view(fine, [CHANGES, HEALTH], now=NOW + timedelta(hours=3)).ours
    assert "- OLD, as of 2026-12-31 16:00 UTC, check it again: Nothing needs a look." in late
    assert "- Nothing changed." in late  # a night's work still stands on the same commit


def test_a_section_with_no_fact_says_so_and_no_section_is_no_text() -> None:
    assert (
        "Open work:\n- NOT KNOWN: no fact was collected for this part." in view(sheet(), [OPEN], now=NOW).ours
    )
    nothing = view(sheet(), [], now=NOW)
    assert (nothing.text, nothing.size) == ("", 0)


# ---- how much


def test_the_size_is_a_hard_limit_and_what_is_not_known_goes_first() -> None:
    many = [fact(f"changes.pull.{n}", f"Pull request #{n} was merged.", "ünï" * 30) for n in range(60)]
    lost = [fact(f"open.pull.{n}", f"Pull request #{n} is open.", "x " * 40) for n in range(30)]
    whole = sheet(*many, *lost, unknown("open.pulls"), unknown("changes.files"))
    seen = view(whole, [CHANGES, OPEN], now=NOW)
    assert ROLE_BYTES - 300 < seen.size <= ROLE_BYTES
    assert seen.ours.count("NOT KNOWN: It is not known.") == 2
    shown = seen.ours.count("#")
    assert seen.left_out == 90 - shown
    assert "more not shown here: there may be more to know." in seen.ours
    assert seen.ours.count("was merged") > 3
    assert seen.ours.count("is open") > 3  # by turns: one section never takes all the room
    board = board_view(whole, ALL_SECTIONS, now=NOW)
    assert seen.size < board.size <= BOARD_BYTES


def test_a_limit_too_small_for_the_frame_is_a_mistake() -> None:
    with pytest.raises(ValueError, match="too small"):
        view(sheet(), [OPEN], now=NOW, limit=100)
