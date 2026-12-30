"""What a page certainly marks as planned keeps that mark; a working feature never gets one."""

from __future__ import annotations

import time

import pytest

from agentzaaheen.core.sdk.repo_files import ReadingRoom
from agentzaaheen.core.sdk.site_status import is_planned
from agentzaaheen.core.sdk.site_words import planned_names, site_words

LIST = "One list for the whole house."


def lines(code: str) -> list[str]:
    return site_words(code).splitlines()


# ---- certain marks


def test_an_item_in_the_pages_data_keeps_its_mark_and_its_short_name() -> None:
    page = """export const FEATURES = [
      { name: "Food tracker", status: "Live", live: true, body: "Know what is in the cupboard." },
      { name: "Guest Follow-up", status: "Soon", live: false, body: "Every guest hears from us." },
    ];"""
    assert lines(page) == [
        "Know what is in the cupboard.",
        "[planned] Guest Follow-up | Every guest hears from us.",
    ]
    assert planned_names(site_words(page)) == ("Guest Follow-up",)
    assert "[planned] Guest Follow-up" in ReadingRoom().take("web/app/page.tsx", page).text


@pytest.mark.parametrize(
    "mark",
    [
        "live: false", "isLive: false", '"live": false', "released: false", "launched: false",
        "comingSoon: true", "coming_soon: true", 'status: "soon"', "status: 'Coming soon'", "status: SOON",
        'badge: "Coming in March"', 'stage: "planned"', 'status: "planned"', "status: Status.ComingSoon",
        'tags: ["Soon"]', 'availability: "Not available yet"',
    ],
)  # fmt: skip
@pytest.mark.parametrize("first", [True, False])
def test_every_way_to_write_it_in_data_before_or_after_the_name(mark: str, first: bool) -> None:
    named = f'title: "Shared lists", text: "{LIST}"'
    item = f"{mark}, {named}" if first else f"{named}, {mark}"
    page = f'const items = [{{ {item} }}, {{ title: "Food tracker", text: "Know what you have." }}];'
    assert lines(page) == [f"[planned] Shared lists | {LIST}", "Know what you have."]


@pytest.mark.parametrize(
    "card",
    [
        f"<div><h3>Shared lists</h3><span>Coming soon</span><p>{LIST}</p></div>",
        f"<div><Badge>Soon</Badge><h3>Shared lists</h3><p>{LIST}</p></div>",
        f"<div><h3>Shared lists <span>Soon</span></h3><p>{LIST}</p></div>",
        f"<div><div><h3>Shared lists</h3>{{' '}}<span>soon</span></div><p>{LIST}</p></div>",
        f"<Card onClick={{() => go({{ a: 1 }})}}>"
        f"<CardTitle>Shared lists</CardTitle><b>Soon</b><p>{LIST}</p></Card>",
    ],
)
def test_a_badge_speaks_for_its_own_card_only(card: str) -> None:
    page = f"""export default function Home() {{ return <main><h1>Calm kitchen</h1><p>For busy homes.</p>
      <div className="grid"><div><h3>Food tracker</h3><p>Know what you have.</p></div>{card}
      <div><h3>Meal plans</h3><p>Plan a week at once.</p></div></div></main>; }}"""
    assert lines(page) == [
        "For busy homes.", "Know what you have.", f"[planned] Shared lists | {LIST}", "Plan a week at once.",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "page",
    [
        "<ul><li>Food tracker</li><li>Shared lists <em>Soon</em></li><li>Meal plans</li></ul>",
        "<table><tr><td>Tracker</td><td>Live</td></tr><tr><td>Shared lists</td><td>Soon</td></tr></table>",
    ],
)
def test_a_short_name_alone_with_its_badge_is_an_item(page: str) -> None:
    assert planned_names(site_words(page)) == ("Shared lists",)


# ---- a working feature is never called planned


@pytest.mark.parametrize(
    "page",
    [
        # The page's own hero, and a badge that belongs to a link in it.
        "<div><h1>Family Meal Planner</h1><p>Plan meals together.</p><a>App Store</a>"
        "<span>Coming soon</span></div>",
        "<div><h1>Family Meal Planner</h1><span>Coming soon</span></div>",
        "<h1>Family Meal Planner <span>Soon</span></h1>",
        "<header><b>Family Meal Planner</b><i>Soon</i></header>",
        "<div><h2>Meal Planner</h2><p>Plan meals together.</p><a>App Store</a><span>Coming soon</span></div>",
        "<div><h2>Meal Planner</h2><p>Plan meals together.</p><span>Coming soon</span></div>",
        "<div><a>App Store</a><span>Coming soon</span></div>",
        'const HERO: Hero = { title: "Family Meal Planner", badge: "Coming soon" };',
        # Sample data, categories and features that are named with such words.
        'const demo = [{ title: "Fix it", status: "in progress" }, { title: "Paint", status: "todo" }];',
        "<div><h3>Task board</h3><Badge>Todo</Badge><p>See what is left.</p></div>",
        "<div><h3>Code review</h3><Badge>Development</Badge><p>Find faults early.</p></div>",
        "<div><h3>Your visits</h3><Badge>Upcoming</Badge><p>Know who comes next.</p></div>",
        'const a = [{ name: "Full tables", waitlist: true, body: "Guests queue from their phone." }];',
        'const a = [{ name: "Reports", status: "preview" }, { name: "Plans", stage: "later" }];',
        'const mugs = [{ name: "Blue mug", available: false, body: "A mug for tea." }];',
        '<Toast live={false} title="Saved lists"><p>Your list is saved.</p></Toast>',
        # A heading that is only a status does not say where its part of the page ends.
        "<main><section><h2>Coming soon</h2></section>"
        "<section><h2>Works today</h2><p>Track bills.</p></section></main>",
        "<main><h2>Coming soon</h2><p>More to come here.</p><section><h2>Today</h2><h3>Invoice tracking</h3>"
        "</section></main>",
        # More than one item the badge can belong to.
        "<div><h3>Food tracker</h3><i>Live</i><h3>Shared lists</h3><i>Soon</i></div>",
        "<div><h2>Our tools</h2><p>Shared lists</p><span>Soon</span></div>",
        "<div><h2>Our tools</h2><span>Soon</span><p>Shared lists</p></div>",
        "<div><b>Food tracker</b><i>Soon</i><b>Shared lists</b></div>",
        # Decided by the running page.
        "<div>{all.map((i) => <div><h3>{i.name}</h3>{i.live ? null : <b>Soon</b>}</div>)}<h3>Food</h3></div>",
        "<div><h3>{name}</h3><b>Soon</b><i>Food tracker</i></div>",
        'const a = [{ name: "Food tracker", badge: isNew ? "Soon" : "Live" }];',
        'const a = [{ name: "Food tracker", live: true, badge: "Soon" }];',
        # Ordinary words.
        "<p>We always reply <b>soon</b></p>",
        "<li>We always reply <b>soon</b></li>",
        "<div><h3>Live music</h3><p>Every Friday in the bar.</p></div>",
        'const a = { title: "Live music", status: "We hope to see you soon." };',
        'const filters = ["All", "Live", "Soon", "Beta"];',
        'const T = { name: "One thing here", b: "x", c: "x", d: "x", e: "x", f: "x", g: "x", h: "x",'
        ' badge: "Coming soon" };',
    ],
)  # fmt: skip
def test_an_uncertain_mark_is_no_mark(page: str) -> None:
    assert "[planned]" not in site_words(page)


def test_an_uncertain_badge_stays_beside_its_nearest_text() -> None:
    page = "<div><h1>Meal Planner</h1><p>Plan your meals.</p><a>App Store</a><i>Soon</i></div>"
    assert lines(page) == ["Plan your meals.", "App Store | Soon"]


def test_only_a_whole_text_says_it() -> None:
    assert is_planned("Coming in early 2031!")
    assert is_planned("(coming soon)")
    assert not is_planned("Available in 40 countries")
    assert not is_planned("soon " * 50)


@pytest.mark.parametrize(
    "piece",
    [
        "/*", "<!--", "<style", "<style>", "<script>", '\\"', "`", "import a from ", "<meta ", "<a ", "<a>",
        "</a>", "<a></b>", "{", "}", "[", "{]", "<b>Soon</b>", "<div><b>Soon</b>", '{status:"soon",', "a:",
        " ", "soon ", "(", " - ", "<h2>Soon</h2><p>Shared lists</p>", "<h3>Shared lists</h3><b>Soon</b>",
        "<p>Shared lists (soon)</p>", "<i>Soon</i><b>Shared lists</b>", "live:false,", "<a {", '<a "',
        "<a '{", "{name:'A b',live:false},", "/", "<a/", "{a:", "class={`", "<x {{",
    ],
)  # fmt: skip
def test_hostile_code_is_read_in_a_short_time(piece: str) -> None:
    for start in ("", "<div>"):
        began = time.perf_counter()
        site_words((start + piece * 200_000)[:200_000])
        assert time.perf_counter() - began < 5  # about a second; a pattern that reads again takes minutes


def test_a_letter_that_grows_in_small_print_moves_nothing() -> None:
    """The Turkish dotted I is one letter and its small form two: places after it must still match."""
    page = (
        "<style>.a { color: red }</style><p>\u0130stanbul has a new cafe.</p>"
        "<!-- a note --><p>Open every single day.</p>"
    )
    assert site_words(page).splitlines() == ["\u0130stanbul has a new cafe.", "Open every single day."]


def test_a_setting_that_is_not_a_name_is_no_planned_feature() -> None:
    assert planned_names(site_words('const flags = [{ name: "chat_v2_x9", live: false }];')) == ()


def test_a_badge_alone_deep_in_the_page_belongs_to_nothing() -> None:
    deep = f"{'<div>' * 30}<span>Coming soon</span>{'</div>' * 30}"
    page = f"<section><h3>Shared lists</h3>{deep}</section>"
    assert planned_names(site_words(page)) == ()
