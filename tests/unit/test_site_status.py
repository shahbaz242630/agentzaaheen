"""What a page marks as planned keeps that mark, however short; a status word in a sentence is no mark."""

from __future__ import annotations

import time

import pytest

from agentzaaheen.core.sdk.repo_files import ReadingRoom
from agentzaaheen.core.sdk.site_status import status_of
from agentzaaheen.core.sdk.site_words import planned_names, site_words

DATA = """
export const FEATURES = [
  { id: "food", name: "Food tracker", blurb: "Know what is in the cupboard.", status: "Live", live: true },
  { id: "lists", name: "Shared lists", blurb: "One list for the whole house.", status: "Soon", live: false },
  { id: "scan", name: "Receipt scan", blurb: "Take a photo of the bill.", status: "Beta" },
];
"""


def lines(code: str) -> list[str]:
    return site_words(code).splitlines()


def test_items_in_the_pages_data_keep_their_status_and_their_short_names() -> None:
    assert lines(DATA) == [
        "[live] Food tracker | Know what is in the cupboard.",
        "[planned] Shared lists | One list for the whole house.",
        "[beta] Receipt scan | Take a photo of the bill.",
    ]
    assert planned_names(site_words(DATA)) == ("Shared lists",)


@pytest.mark.parametrize(
    "mark",
    [
        "live: false", "isLive: false", '"live": false', "comingSoon: true",
        "coming_soon: true", 'status: "soon"', "status: 'Coming soon'", 'status: "in-development"',
        'badge: "Coming in March"', 'stage: "planned"', "status: Status.ComingSoon", "status: SOON",
        'tags: ["Soon"]', 'availability: "waitlist"', "live: false, beta: true",
    ],
)  # fmt: skip
@pytest.mark.parametrize("first", [True, False])
def test_every_way_to_write_it_in_data_before_or_after_the_name(mark: str, first: bool) -> None:
    named = 'title: "Shared lists", text: "One list for the whole house."'
    item = f"{mark}, {named}" if first else f"{named}, {mark}"
    page = f'const items = [{{ {item} }}, {{ title: "Food tracker", text: "Know what you have." }}];'
    assert lines(page) == ["[planned] Shared lists | One list for the whole house.", "Know what you have."]


@pytest.mark.parametrize("mark", ["live: true", "comingSoon: false", 'status: "available"', "soon: false"])
def test_a_live_item_is_never_planned(mark: str) -> None:
    assert planned_names(site_words(f'const a = {{ name: "Food tracker", {mark} }};')) == ()


def test_a_mark_on_a_group_counts_for_what_is_in_it_unless_an_item_says_otherwise() -> None:
    page = """const next = { heading: "Coming soon", items: [
      { name: "Shared lists" }, { name: "Food tracker", live: true }] };"""
    assert lines(page) == ["[planned] Shared lists", "[live] Food tracker"]


@pytest.mark.parametrize(
    "card",
    [
        "<div><h3>Shared lists</h3><Badge>Soon</Badge><p>One list for the whole house.</p></div>",
        "<div><Badge>Soon</Badge><h3>Shared lists</h3><p>One list for the whole house.</p></div>",
        "<div><h3>Shared lists</h3><p>One list for the whole house.</p><span>Coming soon</span></div>",
        "<div><h3>Shared lists <span>Soon</span></h3><p>One list for the whole house.</p></div>",
        "<div><div><h3>Shared lists</h3><span>soon</span></div><p>One list for the whole house.</p></div>",
        "<div><h3>Shared lists (coming soon)</h3><p>One list for the whole house.</p></div>",
        '<Card title="Shared lists" status="soon"><p>One list for the whole house.</p></Card>',
        '<Card comingSoon title="Shared lists"><p>One list for the whole house.</p></Card>',
        '<Card title="Shared lists" live={false}><p>One list for the whole house.</p></Card>',
    ],
)
def test_a_badge_speaks_for_its_own_card_only(card: str) -> None:
    page = f"""export default function Home() {{ return <main><h1>A calm kitchen</h1><p>For busy homes.</p>
      <div className="grid"><div><h3>Food tracker</h3><p>Know what you have.</p></div>{card}
      <div><h3>Meal plans</h3><p>Plan a week at once.</p></div></div></main>; }}"""
    found = lines(page)
    marked = [line for line in found if line.startswith("[")]
    assert len(marked) == 1
    assert marked[0].startswith("[planned] Shared lists")
    assert marked[0].endswith(" | One list for the whole house.")
    assert {"Know what you have.", "Plan a week at once."} <= set(found)


@pytest.mark.parametrize(
    "page",
    [
        "<ul><li>Food tracker</li><li>Shared lists <em>Soon</em></li><li>Meal plans</li></ul>",
        "<table><tr><td>Tracker</td><td>Live</td></tr><tr><td>Shared lists</td><td>Soon</td></tr></table>",
        "<div><b>Food tracker</b><i>Live</i><b>Shared lists</b><i>Soon</i></div>",
        "<div><i>Live</i><b>Food tracker</b><i>Soon</i><b>Shared lists</b></div>",
        "<div><h3>Food tracker</h3><i>Live</i><h3>Shared lists</h3><i>Soon</i><h3>Meal plans</h3></div>",
        "<section><h2>Food tracker</h2><p>Y</p><h2>Coming soon</h2><ul><li>Shared lists</li></ul></section>",
        'const rows = [["Food tracker", "Live"], ["Shared lists", "Soon"]];',
    ],
)
def test_items_side_by_side_are_not_mixed_up(page: str) -> None:
    assert planned_names(site_words(page)) == ("Shared lists",)


@pytest.mark.parametrize(
    "page",
    [
        "<p>Write to us and we reply soon</p>",
        "<p>We always reply <b>soon</b></p>",
        "<p>There is live music on Friday</p>",
        "<p>Our planned route is on the map</p>",
        "<div><h3>Live music</h3><p>Every Friday in the bar.</p></div>",
        '<nav><a href="/live">Live</a><a href="/food">Food tracker</a></nav>',
        'const a = { title: "Live music", text: "We hope to see you soon." };',
        'const filters = ["All", "Live", "Soon", "Beta"];',
        'const T = { a: "One thing here", b: "x", c: "x", d: "x", e: "x", f: "x", g: "x", h: "x",'
        ' badge: "Coming soon" };',
        "<div>{items.map((i) => <div><h3>{i.name}</h3>{i.live ? null : <span>Soon</span>}</div>)}"
        "<p>Know what you have.</p></div>",
    ],
)
def test_ordinary_words_are_not_marks(page: str) -> None:
    assert "[planned]" not in site_words(page)
    assert "[beta]" not in site_words(page)


def test_only_a_whole_text_is_a_status() -> None:
    assert status_of("Coming in early 2031!", expected=False) == "planned"
    assert status_of("Planned", expected=False) is None  # a word that needs its place
    assert status_of("Planned", expected=True) == "planned"
    assert status_of("Available in 40 countries", expected=True) is None
    assert status_of("soon " * 50, expected=True) is None


def test_the_scout_reads_the_marks() -> None:
    kept = ReadingRoom().take("web/app/page.tsx", DATA)
    assert "[planned] Shared lists" in kept.text


@pytest.mark.parametrize(
    "piece",
    [
        "/*", "<!--", "<style", "<style>", "<script>", '\\"', "`", "import a from ", "<meta ", "<a ", "<a>",
        "</a>", "<a></b>", "{", "}", "[", "{]", "<b>Soon</b>", "<div><b>Soon</b>", '{status:"soon",', "a:",
        " ", "soon ", "(", " - ", "<h2>Soon</h2><p>Shared lists</p>", "<h3>Shared lists</h3><b>Soon</b>",
        "<p>Shared lists (soon)</p>", "<i>Soon</i><b>Shared lists</b>", "live:false,",
    ],
)  # fmt: skip
def test_hostile_code_is_read_in_a_short_time(piece: str) -> None:
    for start in ("", "<div>"):
        began = time.perf_counter()
        site_words((start + piece * 100_000)[:100_000])
        assert time.perf_counter() - began < 10  # about a second; a pattern that reads again takes minutes


def test_a_name_with_a_hyphen_stays_a_name() -> None:
    item = 'name: "Guest Follow-up", status: "Soon", live: false, body: "Every guest hears from us."'
    page = f"const items = [{{ {item} }}]"
    assert site_words(page) == "[planned] Guest Follow-up | Every guest hears from us."
    assert planned_names(site_words(page)) == ("Guest Follow-up",)


def test_sold_out_is_not_planned() -> None:
    assert "[planned]" not in site_words(
        'const mugs = [{ name: "Blue mug", available: false, body: "A mug for tea." }]'
    )
