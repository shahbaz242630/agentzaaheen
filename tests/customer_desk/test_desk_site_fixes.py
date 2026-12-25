"""The website check: an approved fix is really made, and what leaves a doubt is asked, never proposed."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from desk import approvals, evaluate_site, files, prices, site_check
from desk.site_match import meant, resolved, thing
from desk.store import Row, Store
from tests.customer_desk.world import running
from tests.fixtures.customer_desk_sites import SITES
from tests.fixtures.customer_desk_sites.shape import Block, SiteCase, link, page, product, text
from tests.fixtures.customer_desk_sites_2 import SITES as MORE_SITES

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)


def found(case: SiteCase) -> list[Row]:
    """What the check finds on a website, after a yes to every proposal it made and a second check."""
    store = Store(":memory:")
    try:
        lists = [files.parsed(name, words.encode()) for name, words in case.lists]
        with store.tx() as tx, evaluate_site._some_down(case.down):
            evaluate_site._build(tx, case, lists, NOW)
            site_check.run(tx, case.id, NOW)
            first = list(tx.all("SELECT * FROM findings WHERE desk_id = ? ORDER BY rowid", case.id))
            for row in tx.all("SELECT * FROM proposals WHERE desk_id = ? AND state = 'open'", case.id):
                before = tx.one("SELECT * FROM site_blocks WHERE id = ?", row["target"])
                approvals.approve(tx, case.id, row["id"], row["digest"], NOW)
                now = tx.one("SELECT * FROM site_blocks WHERE id = ?", row["target"])
                assert before is not None
                assert now is not None
                assert (before["price"], before["to_path"]) != (now["price"], now["to_path"])
                assert row["after"] in (now["price"], now["to_path"])
            site_check.run(tx, case.id, NOW)
            states = tx.all("SELECT * FROM findings WHERE desk_id = ?", case.id)
            fixed = {row["block_id"] for row in first if row["after"] is not None}
            assert {row["block_id"] for row in states if row["state"] == "fixed"} == fixed
            assert not [r for r in states if r["state"] != "fixed" and r["block_id"] in fixed]
            assert not tx.number("SELECT COUNT(*) FROM proposals WHERE state = 'open'")
        return first
    finally:
        store.close()


@pytest.mark.parametrize("case", [*SITES, *MORE_SITES], ids=lambda case: case.id)
def test_every_approved_fix_changes_the_page_and_the_fault_is_gone(case: SiteCase) -> None:
    found(case)


def shop(rows: str, *blocks: Block) -> list[tuple[str, str | None]]:
    """The kind and the proposal of all that is found with this price list and these blocks."""
    case = SiteCase("c", "", "", (page("", "Front", *blocks), page("tea", "Tea")), (("l.csv", rows),))
    return [(row["kind"], row["after"]) for row in found(case)]


ASKED = [("price", None)]


@pytest.mark.parametrize(
    ("listed", "shown", "after"),
    [
        ("80", "95", "80"),
        ('"3,400.00"', "4,300", "3,400"),
        ("3400", "4300.00", "3400.00"),
        ("12.5", "15.20", "12.50"),
        ("12.5", "15", "12.50"),
        ("AED 80", "AED 95", "AED 80"),
        ("80", "95/-", "80/-"),
        ("80", "", "80"),
        ("1100", "\u0669\u0660\u0660", "\u0661\u0661\u0660\u0660"),
        ("80", "95 incl. 5% VAT", "80 incl. 5% VAT"),
    ],
)
def test_a_new_price_is_written_the_way_the_page_writes_it(listed: str, shown: str, after: str) -> None:
    assert shop(f"item,price\nGreen tea,{listed}\n", product("Green tea", "", shown)) == [("price", after)]


@pytest.mark.parametrize(
    ("rows", "shown"),
    [
        ("item,price\nGreen tea,80\n", "from 95"),
        ("item,price\nGreen tea,80\n", "95 (was 110)"),
        ("item,price\nGreen tea,80\n", "60 - 95"),
        ("item,price\nGreen tea,80\n", "USD 95"),
        ("item,price\nGreen tea,80\n", "ask us"),
        ("item,price\nGreen tea,80\n", "95 -10%"),
        ("item,price\nGreen tea,80\n", "95 per 100 g"),
        ("item,price\nGreen tea,80\n", "2.350"),
        ("item,price\nGreen tea,80\n", "84"),  # exactly 5% more: perhaps the VAT
        ("item,price\nGreen tea,5 to 7\n Black tea,9\n", "95"),
        ("item,price\nGreen tea,2.350\nBlack tea,9\n", "95"),
        ("item,price excl vat\nGreen tea,80\n", "80"),
        ("item,price incl vat\nGreen tea,84\n", "80"),
        ("item,price eur\nGreen tea,80\n", "95"),
        ("item,price usd\nGreen tea,80\n", "80"),
        ("item,cost\nGreen tea,80\n", "95"),
        ("item,cost price\nGreen tea,80\n", "95"),
        ("item,price,member price\nGreen tea,80,70\n", "95"),
        ("item,price,sale price\nGreen tea,80,70\n", "80"),
        ("item,price\nGreen tea,80\nGreen tea,85\n", "80"),
        ("item,size,price\nGreen tea,50 g,80\nGreen tea,100 g,150\n", "95"),
    ],
)
def test_what_leaves_a_doubt_is_asked_and_nothing_is_proposed(rows: str, shown: str) -> None:
    assert shop(rows, product("Green tea", "", shown)) == ASKED


@pytest.mark.parametrize(
    ("rows", "shown"),
    [
        ("item,price\nGreen tea,2350\n", "2.350"),
        ("item;price\nGreen tea;2.350\nBlack tea;9,50\n", "2350"),
        ("item,price\nGreen tea,2.350\nBlack tea,9\n", "2,350"),
        ("item,cost price,price\nGreen tea,31,80\n", "80"),
        ("item,price usd,price aed\nGreen tea,20,80\n", "80"),
        ("item,price excl vat\nGreen tea,79\n", "83 incl. VAT"),
        ("item,price incl vat\nGreen tea,84\n", "80 + 5% VAT"),
        ("item,price\nGreen tea,80\n", "from 80"),
        ("item,price usd\nGreen tea,20\n", "73.50"),
        ("item,price,sale price\nGreen tea,80,70\n", "was 80 now 70"),
        ("item code,item name,price\n17,Green tea,80\n", "80"),
    ],
)
def test_the_same_price_written_otherwise_is_right(rows: str, shown: str) -> None:
    assert shop(rows, product("Green tea", "", shown)) == []


def test_vat_said_in_the_text_counts_unless_the_texts_disagree() -> None:
    rows, tea = "item,price before vat\nGreen tea,80\n", product("Green tea", "", "80")
    assert shop(rows, text("VAT is included in all our prices."), tea) == [("price", "84")]
    assert shop(rows, text("Prices do not include VAT."), tea) == []
    both = (text("Prices include VAT."), text("Our prices exclude VAT."))
    assert prices.vat_said_of_prices("Prices include VAT. Some prices exclude VAT.") == ""
    assert shop(rows, *both, tea) == ASKED


def test_a_product_in_no_list_and_one_with_a_line_that_cannot_be_used_are_named() -> None:
    rows = "item,price\nBlack tea,9\nMint tea,ask\n"
    case = SiteCase(
        "c", "", "", (page("", "F", product("Tea pot", "", "50"), product("Mint tea", "", "8")),),
        (("l.csv", rows),),
    )  # fmt: skip
    pot, mint = (row["text"] for row in found(case))
    assert pot == "Tea pot: it is on your website for 50, but in no price list you gave me."
    assert mint.startswith(
        "Mint tea: the website says 8. I cannot read one certain price for it in your list"
    )


def test_one_price_for_all_sizes_is_only_proposed_when_the_website_has_one_size() -> None:
    rows, small = "item,price\nGreen tea,80\n", product("Green tea", "small", "95")
    assert shop(rows, small) == [("price", "80")]
    assert shop(rows, small, product("Green tea", "large", "80")) == ASKED


@pytest.mark.parametrize(
    ("one", "other"),
    [
        (("Boxes of 3 candles", ""), ("Candle box 3", "")),
        (("Juice 1.5 L", ""), ("juice", "1500ml")),
        (("Shirt", "X-Large"), ("Shirts", "XL")),
        (("Shirt", "m"), ("Shirt Medium", "")),
        (("Lady's bag", "one size"), ("Ladys bag", "")),
        (("Massage", "1 hour"), ("Massage 60 mins", "")),
        (("Eggs", "two dozen"), ("Eggs", "24 pcs")),
        (("Gray scarf", ""), ("Scarf, grey", "")),
    ],
)
def test_one_product_written_in_two_ways(one: tuple[str, str], other: tuple[str, str]) -> None:
    assert thing(*one) == thing(*other)


@pytest.mark.parametrize(
    ("one", "other"),
    [("Cable 1 m", "Cable 2 m"), ("Vitamin C", "Vitamin D"), ("Tea", "Tea pot"), ("Rug 2 kg", "Rug 2 m")],
)
def test_products_that_are_only_alike_stay_apart(one: str, other: str) -> None:
    assert thing(one) != thing(other)


PAGES = {
    "/shop/": "Home", "/shop/women": "Women", "/shop/sofa-beds": "Sofa beds", "/shop/offer-2026": "Offer",
    "/shop/blue-lamps": "Blue lamps", "/shop/about-us": "Who we are",
}  # fmt: skip


@pytest.mark.parametrize(
    ("to", "words", "page"),
    [
        ("/shop/About_Us.php", "x", "/shop/about-us"),
        ("/about-us/", "x", "/shop/about-us"),
        ("/index.html", "Home", "/shop/"),
        ("/shop/sofa-bedz", "Look here", "/shop/sofa-beds"),
        ("/shop/men", "Men", None),
        ("/shop/offer-2025", "Our offer", None),
        ("/shop/blu-lamps", "Lamps", "/shop/blue-lamps"),
        ("/shop/glue-lamps", "Glue lamps", None),
        ("/shop/zebra", "Zebra", None),
        ("/shop/shop/women", "Women", "/shop/women"),
        ("/shop/old/sofa-beds", "Sofa beds", "/shop/sofa-beds"),
        ("/shop/garden/sofa-beds", "Garden sofa beds", None),  # the words speak of what would be lost
    ],
)
def test_a_link_is_only_mended_when_one_page_was_surely_meant(to: str, words: str, page: str | None) -> None:
    assert meant(to, words, PAGES, "/shop/") == page


@pytest.mark.parametrize(
    ("to", "path"),
    [
        ("tea", "/shop/tea"), ("tea?a=b#c", "/shop/tea"), ("#c", "/shop/x"), (" /shop/a%20b ", "/shop/a b"),
        ("../old", "/old"), ("mailto:a@example.com", None), ("//example.com/shop/", None),
        ("https:///shop/tea", "https:///shop/tea"), ("https://[", "https://["),
    ],
)  # fmt: skip
def test_an_address_is_read_as_a_browser_reads_it(to: str, path: str | None) -> None:
    assert resolved("/shop/x", to) == path


def test_links_that_lead_nowhere_are_told() -> None:
    links = (link("Old", "../old"), link("Half", "https:///shop/tea"), link("Tea", "tea#top"))
    assert shop("item,price\nTea,1\n", *links) == [("link", None), ("link", "/shop/tea")]


def test_a_price_never_reads_as_something_it_is_not() -> None:
    for number in ("1,2,3", "12,34.5", "1.2345,6,7"):
        assert prices.readings(number) == ()
    assert prices.readings("1,234,567.5") == (Decimal("1234567.5"),)
    assert prices.readings("0.500") == (Decimal("0.5"),)
    assert prices.read("9" * 301).readings == ()


def test_the_front_page_answers_without_its_last_slash() -> None:
    with running() as world:
        assert world.visitor().http.get("/shop", follow_redirects=True).status_code == 200


def names(findings: Sequence[Row]) -> list[str]:
    return [row["kind"] for row in findings]


def test_a_page_that_is_down_is_told_once_even_when_only_the_menu_leads_to_it() -> None:
    pages = (page("", "F", link("A", "tea")), page("tea", "Tea"), page("jobs", "Jobs"))
    assert (
        names(found(SiteCase("c", "", "", pages, down={"/shop/tea": 500, "/shop/jobs": 503}))) == ["page"] * 2
    )
    assert names(found(SiteCase("c", "", "", pages, down={"/shop/": 503}))) == ["page"]
