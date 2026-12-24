"""The words a website shows its visitors, taken out of its code: for projects with no product document."""

from __future__ import annotations

import pytest

from agentzaaheen.core.sdk.repo_files import ReadingRoom, pick_files
from agentzaaheen.core.sdk.site_words import MAX_SITE_FILES, is_site_file, pick_site_files, site_words

PAGE = """
import { Button } from "some long package name";
/* A note between developers about the page. */
// Another note that nobody outside should read.
export const HERO = {
  headline: "Bread for busy people, baked at dawn.",
  lead: 'We don\\'t sell yesterday\\'s loaves.',
  link: "https://bakery.example/about us now",
  className: "mx-auto w-full px-6 sm:px-8",
};
export default function Home() {
  const open = a > 1 && b < 2;
  return <main className="flex flex-1 flex-col"><h1>Fresh bread &amp; cakes</h1><p>Order</p>
    <p>Fresh bread &amp; cakes</p></main>;
}
"""


def test_only_what_a_visitor_reads_is_kept_and_each_line_once() -> None:
    assert site_words(PAGE).splitlines() == [
        "Bread for busy people, baked at dawn.",
        "We don't sell yesterday's loaves.",
        "Fresh bread & cakes",
    ]


def test_a_plain_page_gives_its_description_and_no_styles_or_scripts() -> None:
    page = (
        '<meta name="description" content="Meal plans for families.">'
        "<style>body { color: red }</style><script>let a = 'one two three four'</script>"
        "<!-- a hidden note here --><p>Plan a week in five minutes.</p>"
    )
    assert site_words(page).splitlines() == ["Meal plans for families.", "Plan a week in five minutes."]


def test_the_landing_text_comes_first_then_the_home_page_then_the_layout() -> None:
    paths = [
        "web/app/layout.tsx", "web/app/(site)/page.tsx", "web/app/deep/settings/page.tsx",
        "web/app/landing-copy.ts", "web/test/landing-copy.spec.ts", "emails/hero.tsx", "src/lib/heroes.ts",
    ]  # fmt: skip
    assert pick_site_files(paths) == [
        "web/app/landing-copy.ts", "web/app/(site)/page.tsx", "web/app/layout.tsx",
    ]  # fmt: skip
    assert len(pick_site_files([*paths, "a/hero.tsx", "b/hero.tsx"])) == MAX_SITE_FILES


@pytest.mark.parametrize("path", ["pages/index.vue", "index.html", "src/routes/_index.tsx", "app/home.jsx"])
def test_a_home_page_is_known_in_any_framework(path: str) -> None:
    assert is_site_file(path)


@pytest.mark.parametrize("path", ["src/index.ts", "README.md", "app/api/page.tsx", "dist/index.html"])
def test_other_files_are_not_a_websites_words(path: str) -> None:
    assert not is_site_file(path)


def test_the_scout_reads_them_after_the_documents_as_words_only() -> None:
    picked = pick_files(["README.md", "package.json", "web/app/page.tsx"])
    assert picked == ["README.md", "web/app/page.tsx", "package.json"]
    kept = ReadingRoom().take("web/app/page.tsx", PAGE)
    assert kept.text.startswith("Bread for busy people")
    assert "import" not in kept.text
