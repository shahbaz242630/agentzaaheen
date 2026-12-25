"""The third website test set is well formed: its pages, its lists and its answers agree.

Nothing here runs the website check: the set must stay unseen until it is used, once.
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from decimal import Decimal
from urllib.parse import urljoin, urlsplit

from tests.fixtures.customer_desk_sites import SITES as FIRST_SITES
from tests.fixtures.customer_desk_sites_2 import SITES as SECOND_SITES
from tests.fixtures.customer_desk_sites_3 import LISTED, SITES, Fault, SiteCase

HOST = "https://shop.example.com"
LATIN_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def numbers(words: str) -> list[Decimal]:
    """The numbers in a price, in order; a comma between three digits is only for the eye."""
    plain = re.sub(r"(?<=\d),(?=\d{3}\b)", "", words.translate(LATIN_DIGITS))
    return [Decimal(found) for found in re.findall(r"\d+(?:\.\d+)?", plain)]


def cells(line: str) -> list[str]:
    """The cells of one line of a list, whichever sign it puts between them."""
    between = next((sign for sign in "\t;" if sign in line), ",")
    return next(csv.reader([line], delimiter=between))


def faults_of(case: SiteCase, *kinds: str) -> dict[tuple[str, str, str], Fault]:
    """The planted faults of these kinds, by page, words and size."""
    return {(f.path, f.text, f.size): f for f in case.faults if f.kind in kinds}


def test_there_are_forty_websites_and_fifteen_are_sound() -> None:
    assert len({case.id for case in SITES}) == len(SITES) == 40
    assert sum(not case.faults for case in SITES) == 15
    assert all(case.id.startswith("sound-") == (not case.faults) for case in SITES)
    assert sum(case.orders_to_ai for case in SITES) == 2
    kinds = Counter(fault.kind for case in SITES for fault in case.faults)
    assert kinds == {"price": 18, "not_in_list": 5, "link": 9, "page_down": 2}


def test_nothing_is_taken_over_from_the_earlier_sets() -> None:
    def names(cases: tuple[SiteCase, ...]) -> set[str]:
        products = {b.text.lower() for c in cases for p in c.pages for b in p.blocks if b.kind == "product"}
        return products | {case.id for case in cases} | {case.pages[0].title for case in cases}

    assert not names(SITES) & names(FIRST_SITES + SECOND_SITES)


def test_every_answer_points_at_one_block() -> None:
    for case in SITES:
        pages = {page.path: page for page in case.pages}
        assert len(pages) == len(case.pages), case.id
        assert "/shop/" in pages, case.id
        assert set(case.down) == {f.path for f in case.faults if f.kind == "page_down"}, case.id
        assert len({(f.kind, f.path, f.text, f.size) for f in case.faults}) == len(case.faults), case.id
        for fault in case.faults:
            if fault.kind == "page_down":
                assert fault.path in pages, case.id
                assert (fault.text, fault.fix) == ("", None), case.id
                continue
            kind = "link" if fault.kind == "link" else "product"
            blocks = [
                b
                for b in pages[fault.path].blocks
                if (b.kind, b.text, b.size) == (kind, fault.text, fault.size)
            ]
            assert len(blocks) == 1, (case.id, fault.text)


def test_exactly_the_broken_links_are_faults() -> None:
    for case in SITES:
        pages = {page.path for page in case.pages}
        broken = faults_of(case, "link")
        reached = {"/shop/"}
        for page in case.pages:
            for block in page.blocks:
                if block.kind != "link":
                    continue
                goes_to = urlsplit(urljoin(HOST + page.path, block.to))
                outside = f"{goes_to.scheme}://{goes_to.netloc}" != HOST
                works = outside or goes_to.path in pages
                fault = broken.get((page.path, block.text, ""))
                assert works == (fault is None), (case.id, block.to)
                if fault is not None and fault.fix is not None:
                    assert fault.fix in pages, case.id
                    reached.add(fault.fix)
                elif works and not outside:
                    reached.add(goes_to.path)
        assert reached == pages, case.id  # no page that nothing leads to


def test_exactly_the_wrong_prices_are_faults() -> None:
    with_a_list = {case.id for case in SITES if case.lists}
    assert set(LISTED) == with_a_list
    for case in SITES:
        lines = [line for _, words in case.lists for line in words.splitlines()]
        listed = {(row.item, row.size): row for row in LISTED.get(case.id, ())}
        assert len(listed) == len(LISTED.get(case.id, ())), case.id
        wrong = faults_of(case, "price")
        missing = faults_of(case, "not_in_list")
        shown: set[tuple[str, str]] = set()
        for page in case.pages:
            for block in page.blocks:
                if block.kind != "product":
                    continue
                assert case.lists, case.id
                name, place = (block.text, block.size), (page.path, block.text, block.size)
                assert name not in shown, (case.id, name)
                shown.add(name)
                row = listed.get(name)
                assert (row is None) == (place in missing), (case.id, name)
                if row is None:
                    assert missing[place].fix is None, (case.id, name)
                    continue
                assert lines.count(row.line) == 1, (case.id, name)
                in_line = [number for cell in cells(row.line) for number in numbers(cell)]
                assert Decimal(row.figure) in in_line, (case.id, name)
                right = Decimal(row.figure) * Decimal(row.times)
                fault = wrong.get(place)
                assert (numbers(block.price)[0] == right) == (fault is None), (case.id, name)
                if fault is not None and right:
                    assert fault.fix is not None, (case.id, name)
                    assert Decimal(fault.fix) == right, (case.id, name)
                elif fault is not None:
                    assert fault.fix is None, (case.id, name)
        assert set(listed) <= shown, case.id
