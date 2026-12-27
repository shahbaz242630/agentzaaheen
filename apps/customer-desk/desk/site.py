"""The made-up website of the made-up shop: one per desk, served by this app under ``/shop/``.

:func:`answer` is the whole website: a path in, a status and a page out. The visitor's browser
gets it through the route, and the agent reads exactly the same pages through the same function
(``site_check``). There is no address in it and no network behind it, so nothing a visitor
types can point the agent at another website.

Every text is escaped, and no page has a script or an inline style. After the seed a page can
only change through an approved proposal: the database refuses anything else (``store``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from uuid import uuid4

from desk.store import Row, Tx

ROOT = "/shop/"
NEWS = "/shop/news"
AFTER_PRICE = " dirhams"  # what the page writes after every price
STYLE_PATH = "/shop/style.css"
BROKEN_LINK = "/shop/gift-boxs"
WRONG_PRICE = ("Brass table lamp", "102")  # the price list says 120


@dataclass(frozen=True)
class _Block:
    kind: str  # "text", "product" or "link"
    text: str
    size: str = ""
    price: str = ""
    to: str = ""


def _text(text: str) -> _Block:
    return _Block("text", text)


def _product(item: str, size: str, price: str) -> _Block:
    return _Block("product", item, size, price)


def _link(text: str, to: str) -> _Block:
    return _Block("link", text, to=to)


PAGES: Sequence[tuple[str, str, Sequence[_Block]]] = (
    (ROOT, "Desert Rose Trading", (
        _text("Incense burners, candles, lamps, ceramics, cushions, throws and gift boxes of dates."),
        _text("Open Monday to Saturday, 9:00 to 18:00. Closed on Sunday."),
        _link("See lamps and burners", "/shop/lamps-and-burners"),
        _link("See everything for table and home", "/shop/table-and-home"),
        _link("Find a gift", BROKEN_LINK),
    )),
    ("/shop/lamps-and-burners", "Lamps and burners", (
        _text("Light and scent for quiet evenings."),
        _product("Clay incense burner", "small", "35"),
        _product("Clay incense burner", "large", "55"),
        _product(WRONG_PRICE[0], "medium", WRONG_PRICE[1]),
        _product("Candle set", "medium", "40"),
    )),
    ("/shop/table-and-home", "Table and home", (
        _text("Ceramics, cushions and throws."),
        _product("Ceramic bowl", "small", "25"),
        _product("Ceramic bowl", "large", "48"),
        _product("Cushion cover", "small", "30"),
        _product("Cushion cover", "large", "45"),
        _product("Linen throw", "medium", "110"),
        _product("Wool throw", "medium", "140"),
    )),
    ("/shop/gift-boxes", "Gift boxes", (
        _text("Gift wrap and a handwritten card are free on request."),
        _product("Gift box of dates", "medium", "60"),
    )),
    ("/shop/delivery", "Delivery", (
        _text("Delivery takes 2 working days in the city and 3 to 5 elsewhere in the country; none "
        "on Sunday."),
        _text("It costs 20 dirhams, and is free for orders over 200 dirhams. No delivery abroad."),
        _link("Back to the start", ROOT),
    )),
    (NEWS, "News", (_text("What is new with us."),)),
)  # fmt: skip


def fill(tx: Tx, desk_id: str) -> None:
    """Build a fresh desk's website, then seal it: from here on only an approved proposal changes it."""
    for place, (path, title, blocks) in enumerate(PAGES):
        tx.run(
            "INSERT INTO site_pages (desk_id, path, title, place) VALUES (?, ?, ?, ?)",
            desk_id,
            path,
            title,
            place,
        )
        for order, block in enumerate(blocks):
            tx.run(
                "INSERT INTO site_blocks (id, desk_id, path, place, kind, text, size, price, to_path) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                str(uuid4()), desk_id, path, order, block.kind, block.text, block.size, block.price, block.to,
            )  # fmt: skip
    tx.run("UPDATE desks SET sealed = 1 WHERE id = ?", desk_id)


def pages(tx: Tx, desk_id: str) -> Sequence[Row]:
    """The website's pages, in their order."""
    return tx.all("SELECT * FROM site_pages WHERE desk_id = ? ORDER BY place", desk_id)


def posts(tx: Tx, desk_id: str) -> Sequence[Row]:
    """The approved posts, newest first."""
    return tx.all("SELECT * FROM site_posts WHERE desk_id = ? ORDER BY rowid DESC", desk_id)


def answer(tx: Tx, desk_id: str, path: str) -> tuple[int, str]:
    """What this desk's website answers for a path: a status and a page."""
    known = pages(tx, desk_id)
    page = next((row for row in known if row["path"] == path), None)
    if page is None:
        return 404, _html("Page not found", '<p class="lead">This page does not exist.</p>', known, path)
    blocks = tx.all(
        "SELECT * FROM site_blocks WHERE desk_id = ? AND path = ? ORDER BY place", desk_id, page["path"]
    )
    parts = [_block(row) for row in blocks if row["kind"] != "product"]
    if products := [_block(row) for row in blocks if row["kind"] == "product"]:
        parts.append(f'<div class="products">{"".join(products)}</div>')
    if path == NEWS:
        parts += [
            f'<article class="post"><h2>{escape(row["title"])}</h2>{_paragraphs(row["body"])}</article>'
            for row in posts(tx, desk_id)
        ] or ["<p>No news yet.</p>"]
    return 200, _html(page["title"], "".join(parts), known, path)


def signed_out() -> str:
    """The page for somebody without a desk."""
    return _html("Sign in first", '<p class="lead">This made-up website belongs to a demo desk.</p>', (), "")


def _paragraphs(text: str) -> str:
    return "".join(f"<p>{escape(part)}</p>" for part in text.split("\n") if part.strip())


def _block(row: Row) -> str:
    text, block = escape(row["text"]), escape(row["id"])
    if row["kind"] == "link":
        return f'<p><a class="more" data-block="{block}" href="{escape(row["to_path"])}">{text}</a></p>'
    if row["kind"] == "product":
        size, price = escape(row["size"]), escape(row["price"])
        return (
            f'<article class="product" data-block="{block}"><h2 class="item">{text}</h2>'
            f'<p class="size">{size}</p><p class="price">{price}{AFTER_PRICE}</p></article>'
        )
    return f'<p class="lead">{text}</p>'


def _menu_link(row: Row, *, here: bool) -> str:
    name = "Home" if row["path"] == ROOT else row["title"]
    current = ' aria-current="page"' if here else ""
    return f'<a href="{escape(row["path"])}"{current}>{escape(name)}</a>'


def _html(title: str, body: str, known: Sequence[Row], path: str) -> str:
    links = "".join(_menu_link(row, here=row["path"] == path) for row in known)
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{escape(title)}</title><link rel="stylesheet" href="{STYLE_PATH}"></head><body>'
        '<p class="notice">A made-up website for the Agent Zaaheen demo. Nothing here is for sale.</p>'
        f'<header><a class="brand" href="{ROOT}">Desert Rose Trading</a>'
        f'<nav aria-label="Pages">{links}</nav></header>'
        f"<main><h1>{escape(title)}</h1>{body}</main></body></html>"
    )


STYLE = """
@font-face { font-family: "Schibsted Grotesk"; font-weight: 400; font-display: swap;
  src: url("/fonts/schibsted-grotesk-400.woff2") format("woff2"); }
@font-face { font-family: "Schibsted Grotesk"; font-weight: 600; font-display: swap;
  src: url("/fonts/schibsted-grotesk-600.woff2") format("woff2"); }
:root { color-scheme: light dark; --paper: #faf7f2; --card: #ffffff; --ink: #29211a; --soft: #6b5f54;
  --line: #e4dbcf; --accent: #9a4a2f; }
@media (prefers-color-scheme: dark) {
  :root { --paper: #1b1714; --card: #252019; --ink: #f1eae1; --soft: #b5a99c; --line: #3b342c;
  --accent: #e39b7d; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink); line-height: 1.55;
  font-family: "Schibsted Grotesk", "Segoe UI", system-ui, -apple-system, "Noto Sans Arabic", sans-serif; }
.notice { margin: 0; padding: .5rem 1.25rem; font-size: .8125rem; color: var(--soft);
  border-bottom: 1px solid var(--line); }
header, main { max-width: 62rem; margin: 0 auto; padding: 1.25rem; }
header { display: flex; flex-wrap: wrap; gap: .75rem 2rem; align-items: baseline; }
.brand { font-size: 1.125rem; font-weight: 600; color: var(--ink); text-decoration: none; }
nav { display: flex; flex-wrap: wrap; gap: .25rem 1.25rem; }
nav a { color: var(--soft); text-decoration: none; padding: .25rem 0; }
nav a:hover, nav a[aria-current] { color: var(--ink); text-decoration: underline;
  text-underline-offset: .35em; }
a:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; border-radius: 2px; }
h1 { font-size: clamp(1.75rem, 5vw, 2.75rem); line-height: 1.15; font-weight: 600; margin: 1.5rem 0 1rem;
  text-wrap: balance; }
h2 { font-size: 1.0625rem; font-weight: 600; margin: 0; }
.lead { max-width: 38rem; margin: 0 0 .75rem; }
.more { color: var(--accent); }
.products { display: grid; grid-template-columns: repeat(auto-fill, minmax(13rem, 1fr)); gap: 1rem;
  margin-top: 1.5rem; }
.product { background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: 1.125rem; }
.product p { margin: .25rem 0 0; color: var(--soft); }
.product .price { margin-top: .875rem; color: var(--ink); font-weight: 600;
  font-variant-numeric: tabular-nums; }
.post { max-width: 38rem; padding: 1.25rem 0; border-top: 1px solid var(--line); }
.post p { margin: .5rem 0 0; }
"""
