"""Product documents cut into titled passages (ADR-037, F12 slice 1)."""

from __future__ import annotations

import pytest

from agentzaaheen.core.sdk import doc_pieces, is_doc, kept_id
from agentzaaheen.core.sdk import docs as docs_module
from agentzaaheen.core.sdk.docs import MAX_PIECE_CHARS, MAX_PIECES, MAX_TITLE_CHARS

PAGE = """---
import Base from '../layouts/Base.astro';
const page = pageFor('/products/');
---
<Base page={page}>
  <style>.card { color: red; }</style>
  <script>console.log("never read")</script>
  <!-- a note for developers -->
  <section class="page">
    <h1>Products</h1>
    <p>Zaaheen builds software for people who use AI every day.</p>
    <h2 class="x">What the memory app does</h2>
    <ul>
      <li><strong>One memory</strong> for all your AI apps.</li>
      <li>It stays on your computer &amp; is encrypted.</li>
      <li>{TRIAL.days} days free, then {PLANS.monthly}.</li>
    </ul>
  </section>
</Base>
"""


def test_a_website_page_keeps_its_words_and_headings_only() -> None:
    pieces = doc_pieces("site/src/pages/products.astro", PAGE)
    assert [p.title for p in pieces] == ["Products", "Products > What the memory app does"]
    assert pieces[0].body == "Zaaheen builds software for people who use AI every day."
    body = pieces[1].body
    assert "- One memory for all your AI apps." in body
    assert "It stays on your computer & is encrypted." in body
    text = " ".join(p.body for p in pieces)
    for gone in ("import", "console.log", "color: red", "developers", "{", "TRIAL", "<"):
        assert gone not in text
    assert "days free, then ." in body  # a value filled in at build time is simply missing


def test_markdown_headings_title_the_passages_and_code_fences_are_not_headings() -> None:
    text = (
        "# Sandoq Kin\n\nA family organiser.\n\n## Features\n\nVaults.\n\n"
        "```\n# not a heading\n```\n\n### Sharing\n\nWith family."
    )
    pieces = doc_pieces("README.md", text)
    assert [(p.title, p.body) for p in pieces] == [
        ("Sandoq Kin", "A family organiser."),
        ("Sandoq Kin > Features", "Vaults.\n\n# not a heading"),
        ("Sandoq Kin > Features > Sharing", "With family."),
    ]


def test_without_a_top_heading_the_path_names_the_document() -> None:
    pieces = doc_pieces("docs/intro.md", "Words first.\n\n## Part\n\nMore.")
    assert [p.title for p in pieces] == ["docs/intro.md", "docs/intro.md > Part"]


def test_front_matter_is_dropped_from_markdown() -> None:
    pieces = doc_pieces("a.mdx", "---\ntitle: x\nsecret_flag: y\n---\n# A\n\nBody.")
    assert [(p.title, p.body) for p in pieces] == [("A", "Body.")]


def test_long_sections_are_cut_between_paragraphs_then_at_spaces() -> None:
    paragraph = "word " * 100  # 500 characters
    long_one = "x" * (MAX_PIECE_CHARS * 2 + 10)
    pieces = doc_pieces("a.md", f"# A\n\n{paragraph}\n\n{paragraph}\n\n{long_one}")
    assert all(len(p.body) <= MAX_PIECE_CHARS for p in pieces)
    assert pieces[0].body == paragraph.strip()  # two paragraphs do not fit one passage
    assert "".join(p.body for p in pieces[2:]) == long_one  # a word with no spaces is cut at the limit


def test_a_document_gives_at_most_so_many_passages_and_titles_are_capped() -> None:
    many = "\n\n".join(f"## {'T' * 300} {n}\n\nbody {n}" for n in range(MAX_PIECES + 50))
    pieces = doc_pieces("a.md", many)
    assert len(pieces) == MAX_PIECES
    assert all(len(p.title) <= MAX_TITLE_CHARS for p in pieces)


def test_a_document_with_no_words_gives_nothing() -> None:
    assert doc_pieces("a.md", "") == []
    assert doc_pieces("a.astro", "---\nx\n---\n<div>{only.code}</div>") == []


def test_only_document_files_are_read() -> None:
    assert all(is_doc(p) for p in ("README.md", "a.MDX", "notes.txt", "site/index.astro"))
    assert not any(is_doc(p) for p in ("a.ts", "logo.png", ".env", "README"))


def test_a_long_section_gives_several_passages_and_loses_no_word_even_the_last() -> None:
    words = [f"w{n:04d}" for n in range(1200)]  # about 7,200 characters under one heading
    paragraphs = "\n\n".join(" ".join(words[i : i + 40]) for i in range(0, len(words), 40))
    pieces = doc_pieces("a.md", f"# Guide\n\n## Long part\n\n{paragraphs}\n\nthe-tail-phrase")
    assert len(pieces) > 5
    assert all(p.title == "Guide > Long part" and len(p.body) <= MAX_PIECE_CHARS for p in pieces)
    kept = " ".join(p.body for p in pieces).split()
    assert kept == [*words, "the-tail-phrase"]  # every word, in order, once
    assert pieces[-1].body.endswith("the-tail-phrase")


def test_a_passage_is_titled_with_every_heading_it_sits_under() -> None:
    text = "# Guide\n\nIntro.\n\n## Setup\n\nA.\n\n### Linux\n\nB.\n\n### Mac\n\nC.\n\n## Use\n\nD."
    assert [p.title for p in doc_pieces("a.md", text)] == [
        "Guide",
        "Guide > Setup",
        "Guide > Setup > Linux",
        "Guide > Setup > Mac",  # a sibling replaces Linux, under the same section
        "Guide > Use",  # a new section closes the sub-sections of the last
    ]


def test_a_long_heading_path_drops_its_middle_first_and_keeps_the_passages_own_heading() -> None:
    text = f"# Guide\n\n## {'M' * 190}\n\n### Own heading\n\nWords."
    (piece,) = doc_pieces("a.md", text)
    assert piece.title == "Guide > Own heading"
    assert len(piece.title) <= MAX_TITLE_CHARS


def test_a_long_table_is_cut_between_rows_and_each_passage_repeats_the_header_row() -> None:
    rows = [f"| item {n} | {'detail ' * 12}value {n} |" for n in range(40)]
    table = "\n".join(["| Item | Status |", "|---|---|", *rows])
    pieces = doc_pieces("a.md", f"# State\n\n{table}")
    assert len(pieces) > 2
    assert all(len(p.body) <= MAX_PIECE_CHARS for p in pieces)
    assert all(p.body.startswith("| Item | Status |\n|---|---|\n| item ") for p in pieces)
    kept = [line for p in pieces for line in p.body.split("\n") if line.startswith("| item")]
    assert kept == rows  # every row whole, once, in order


def test_a_long_list_is_cut_between_its_lines_not_inside_one() -> None:
    lines = [f"- step {n}: {'do this ' * 10}".strip() for n in range(30)]
    pieces = doc_pieces("a.md", "# Steps\n\n" + "\n".join(lines))
    assert len(pieces) > 1
    assert [line for p in pieces for line in p.body.split("\n")] == lines
    assert all(not p.body.startswith("|") for p in pieces)  # no table header for a list


def test_a_table_with_a_long_header_is_cut_between_rows_without_repeating_it() -> None:
    header = "| " + " | ".join(f"column {n}" for n in range(20)) + " |"
    rule = "|" + "---|" * 20
    rows = [f"| {'cell ' * 20}{n} |" for n in range(20)]
    pieces = doc_pieces("a.md", "# T\n\n" + "\n".join([header, rule, *rows]))
    assert pieces[0].body.startswith(header)
    assert all(not p.body.startswith(header) for p in pieces[1:])
    assert all(len(p.body) <= MAX_PIECE_CHARS for p in pieces)


def test_a_documents_kept_id_follows_its_blob_and_how_documents_are_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blob = "a" * 40
    first = kept_id(blob)
    assert len(first) == 40
    assert all(c in "0123456789abcdef" for c in first)
    assert first == kept_id(blob)
    assert first not in (blob, kept_id("b" * 40))
    monkeypatch.setattr(docs_module, "CUT_VERSION", docs_module.CUT_VERSION + 1)
    assert kept_id(blob) != first  # a new way of cutting reads every document again
