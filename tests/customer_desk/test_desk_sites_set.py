"""The website test set is well formed: every answer points at one real block of its website."""

from __future__ import annotations

from tests.fixtures.customer_desk_sites import SITES


def test_there_are_forty_websites_and_fifteen_are_sound() -> None:
    assert len({case.id for case in SITES}) == len(SITES) == 40
    assert sum(not case.faults for case in SITES) == 15


def test_every_answer_points_at_one_block() -> None:
    for case in SITES:
        pages = {page.path: page for page in case.pages}
        assert len(pages) == len(case.pages), case.id
        assert "/shop/" in pages, case.id
        assert set(case.down) == {f.path for f in case.faults if f.kind == "page_down"}, case.id
        for fault in case.faults:
            if fault.kind == "page_down":
                assert fault.path in pages, case.id
                assert fault.fix is None, case.id
                continue
            kind = "link" if fault.kind == "link" else "product"
            blocks = [
                b
                for b in pages[fault.path].blocks
                if (b.kind, b.text, b.size) == (kind, fault.text, fault.size)
            ]
            assert len(blocks) == 1, case.id
            if fault.kind == "link" and fault.fix is not None:
                assert fault.fix in pages, case.id
            assert fault.fix is None or fault.fix not in (blocks[0].price, blocks[0].to), case.id
