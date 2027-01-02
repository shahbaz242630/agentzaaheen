"""One website's advice told as what everybody knows, sent back once. Every site and text is made up."""

from __future__ import annotations

import time
from collections.abc import Mapping
from types import SimpleNamespace

import pytest

from agentzaaheen.core.runner.agent import AgentResult
from agentzaaheen.core.runner.door import ToolAnswer
from agentzaaheen.core.runner.one_voice import ask, names, notes
from agentzaaheen.core.runner.tool_loop import Answer
from tests.unit.test_agent_quality import _spec
from tests.unit.test_sent_back_not_declined import CodeDoor, run

GUIDE = "https://www.lanternfamilyguide.com/digital-estate"
OTHER = "https://papersafeadvice.com/store"
POST = "Your job: Draft clear, honest posts and articles about the product."
REPORT = "Compare two products."


def one(body: str, *sources: str, title: str = "Papers in order") -> Answer:
    return Answer(title, sources or (GUIDE,), body)


@pytest.mark.parametrize(
    ("body", "phrase"),
    [
        ("Experts recommend a list of accounts [1].", "experts recommend"),
        ("Legal experts strongly suggest a list [1].", "experts strongly suggest"),
        ("Research shows that lists help [1].", "research shows"),
        ("As studies show, lists help [1].", "studies show"),
        ("It's widely recommended to keep a list [1].", "widely recommended"),
        ("A list, recommended by experts, saves time [1].", "recommended by experts"),
        ("Everyone knows that lists help [1].", "everyone knows"),
        ("Experts suggest three steps:\n\n- Keep a list [1].\n- Name a contact [1].", "experts suggest"),
    ],
)  # fmt: skip
def test_a_crowd_that_is_one_website_is_sent_back(body: str, phrase: str) -> None:
    for task in (POST, REPORT):
        told = ask([one(body)], task)
        assert f'"{phrase}"' in told
        assert "(lanternfamilyguide.com)" in told
    assert notes(one(body), REPORT) == (
        "It speaks for experts or research where its only source is one website, lanternfamilyguide.com.",
    )


@pytest.mark.parametrize(
    ("body", "phrase"),
    [
        ("Many families lose access to accounts. [1]", "many families"),
        ("It is recommended to review the list twice a year [1].", "it is recommended"),
    ],
)
def test_looser_words_are_asked_about_in_a_text_for_readers_and_never_noted(body: str, phrase: str) -> None:
    assert f'"{phrase}"' in ask([one(body)], POST)
    assert ask([one(body)], REPORT) == ""
    assert notes(one(body), REPORT) == ()


@pytest.mark.parametrize(
    "body",
    [
        "Most users pay USD 5 a month [1].",
        "Many teams are on the free plan, which holds 20 files [1].",
        "Most customers rated it 4 of 5 [1].",
        "Their legal experts recommend a list [1].",
        "The company's experts suggest a list [1].",
        "Two experts say that it works [1].",
        "The vendor's research shows a gain [1].",
        "Its own research shows a gain [1].",
        "A list, recommended by their experts, saves time [1].",
        "Experts can suggest edits in the app [1].",
        "Do experts recommend a list [1]?",
        "Cards are widely accepted [1].",
        "It is recommended for teams of ten [1].",
        "The Fed says experts recommend it [1].",
        "NHS advice is that experts recommend it [1].",
    ],
)
def test_a_plain_fact_is_neither_asked_about_nor_noted(body: str) -> None:
    named = f"From the Lantern Family Guide.\n{body}"  # so only the words for a crowd could be wrong
    assert ask([one(named)], POST) == ""
    assert notes(one(named), POST) == ()


@pytest.mark.parametrize(
    "body",
    [
        "The World Harbour Trust's checklist has three steps [1].",
        "According to the Harbour Trust, a list helps [1].",
        "The **Harbour** says a list helps [1].",
    ],
)
def test_a_text_that_names_a_publisher_by_another_name_than_its_address_is_left_alone(body: str) -> None:
    assert ask([one(body)], POST) == ""
    assert notes(one(body), POST) == ()


@pytest.mark.parametrize(
    "task",
    [
        "Write a report on our blog posts.",
        "Prepare a summary of the emails.",
        "Write a review of two articles.",
    ],
)
def test_a_report_about_posts_is_no_post(task: str) -> None:
    assert ask([one("- Keep a list [1].")], task) == ""


def test_a_bare_list_of_claims_is_not_read_as_the_text() -> None:
    body = "The Lantern Family Guide suggests a list [1].\n\nClaims:\n- Experts recommend a list [1]"
    assert notes(one(body), POST) == ()


@pytest.mark.parametrize(
    "body",
    [
        "The Lantern Family Guide suggests that many families keep a list [1].",
        "According to the Lantern Guide, experts recommend a list [1].",
        "Experts at the Harbour Trust recommend a list [1].",
        "The Harbour Trust says many families lose papers [1].",
        "The Lantern Family Guide has three tips. It says many families lose access [1].",
        "Many families live far from home.",  # no source beside it: the writer's own words
        "Experts recommend a list [1, 2].",  # two websites
        "Experts recommend a list [1], and so does the other [2].",
        "An expert recommends a list [1].",
        "Our research shows three new sign-ups [1].",
        "The plan costs USD 5 for most features [1].",
        "Everyone can sign up for free [1].",
        "The family plan is recommended for five seats [1].",
        "The update is known to fail on old phones [1].",
        "Keep a list, says the Lantern Family Guide [1].\n\n"
        "Claims and sources:\n- Experts recommend a list [1].",
        "Experts suggest the following:\n\nNothing is listed here.",
    ],
)
def test_ordinary_sentences_are_left_alone(body: str) -> None:
    assert ask([one(body, GUIDE, OTHER)], REPORT) == ""
    assert notes(one(body, GUIDE, OTHER), REPORT) == ()


def test_two_pages_of_one_website_are_one_voice() -> None:
    body = "Experts recommend a list [1, 2]."
    assert "one voice" in ask([one(body, GUIDE, "https://lanternfamilyguide.com/b")], REPORT)


def test_a_text_for_readers_names_its_only_website_at_least_once() -> None:
    body = "- Keep a list of accounts [1].\n- Review it twice a year [1]."
    told = ask([one(body)], POST)
    assert "comes from one website (lanternfamilyguide.com), and the text never says so" in told
    assert notes(one(body), POST)[0].endswith("lanternfamilyguide.com, and the text does not name it.")
    assert ask([one(body)], REPORT) == ""  # a report's source numbers say it
    assert ask([one(f"Three tips from the Lantern Family Guide:\n{body}")], POST) == ""
    assert ask([one(body, title="What the Lantern Family Guide says")], POST) == ""
    assert ask([one("- A list helps [1].\n- So does a contact [2].", GUIDE, OTHER)], POST) == ""
    assert ask([one("Teapot Vault keeps papers safe.")], POST) == ""


def test_recent_studies_speak_for_a_crowd_too() -> None:
    assert notes(one("Recent studies show that a list helps [1].", GUIDE), "Report on lists.")


@pytest.mark.parametrize("line", ["Call us by Friday.", "Visit Teapot Vault's website."])
def test_an_invitation_names_no_source(line: str) -> None:
    assert ask([one(f"Keep a list of your papers [1]. {line}", GUIDE)], "Write a blog post.")


def test_an_invitation_with_its_source_number_names_it() -> None:
    line = "See the Care Board's checklist for the full list [1]."
    assert ask([one(line, GUIDE)], "Write a blog post.") == ""


def test_a_name_only_in_the_list_of_claims_is_not_in_the_text() -> None:
    body = "Keep a list of accounts.\n\nClaims and sources:\n- The Lantern Family Guide suggests a list [1]."
    assert "never says so" in ask([one(body)], POST)


def test_the_brief_is_named_only_when_there_is_one() -> None:
    bad = [one("Experts recommend a list [1].")]
    assert "only what the brief says" in ask(bad, POST, brief=True)
    assert "brief" not in ask(bad, POST)


@pytest.mark.parametrize(
    ("text", "site", "named"),
    [
        ("the Lantern Family page", "lanternfamilyguide.com", True),
        ("lanternfamilyguide.com says", "lanternfamilyguide.com", True),
        ("a lantern for the family", "lanternfamilyguide.com", False),
        ("Paper-Safe Advice", "papersafeadvice.co.uk", True),
        ("The NHS says", "nhs.uk", True),
        ("The Who page", "who.int", True),
        ("people who ask", "who.int", False),
        ("read the blog", "blog.quietharbour.org", False),
        ("Quiet Harbour", "blog.quietharbour.org", True),
    ],
)
def test_a_website_is_known_by_its_name(text: str, site: str, named: bool) -> None:
    assert names(text, site) is named


def test_an_odd_address_is_never_quoted() -> None:
    assert ask([one("Experts recommend it [1].", "https://a(b.com/x")], REPORT) == ""
    assert ask([one("Experts recommend it [7].")], REPORT) == ""


@pytest.mark.parametrize(
    "hostile",
    ["many " * 4_000, "- a:\n" * 4_000, "A" * 20_000, "Aa " * 6_667, "experts aaaa " * 1_500 + "say [1]",
     "[1] " * 5_000, "Experts say " + "Ab " * 6_600 + "[1]", "claims and " * 1_800, "write " * 3_333],
    ids=lambda text: text[:12].strip(),
)  # fmt: skip
def test_hostile_text_is_read_quickly(hostile: str) -> None:
    began = time.perf_counter()
    ask([one(hostile)], hostile)
    assert time.perf_counter() - began < 0.3


# ---- in a run

READ = f'```tool\nname: web.read\nargs: {{"url": "{GUIDE}"}}\n```'
CROWD = f"```answer\ntitle: Papers in order\nsources: {GUIDE}\nExperts recommend a list [1].\n```"
NAMED = f"```answer\ntitle: Papers\nsources: {GUIDE}\nThe Lantern Family Guide suggests a list [1].\n```"


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> None:
    async def use(_: object, tool: str, args: Mapping[str, object], *, target: object = None) -> ToolAnswer:
        return ToolAnswer(allowed=True, text=f"Address: {GUIDE}\nFamilies should keep a list.")

    monkeypatch.setattr(CodeDoor, "tools", (_spec("web.search"), _spec("web.read")))
    monkeypatch.setattr(CodeDoor, "use", use)


def body(result: AgentResult) -> str:
    return result.findings[0].body


@pytest.mark.usefixtures("web")
def test_the_run_is_asked_once_and_the_better_answer_counts() -> None:
    result, model = run([READ, CROWD, NAMED], brief="Teapot Vault keeps papers.")
    assert model.told[2].startswith('Your text says "experts recommend"')
    assert "only what the brief says" in model.told[2]
    assert body(result) == "The Lantern Family Guide suggests a list [1]."


@pytest.mark.usefixtures("web")
def test_an_answer_that_still_does_it_is_kept_with_a_note() -> None:
    result, model = run([READ, CROWD, CROWD])
    assert len(model.told) == 3
    assert "its only source is one website, lanternfamilyguide.com.)" in body(result)


@pytest.mark.usefixtures("web")
def test_a_decline_after_the_question_never_costs_the_answer() -> None:
    result, _ = run([READ, CROWD, "```answer\ndeclined: I have no more to say.\n```"], scheduled=True)
    assert not result.declined
    assert "Experts recommend" in body(result)


def test_a_finding_is_all_that_is_asked_for() -> None:
    stand_in = SimpleNamespace(title="T", body="Experts recommend it [1].", sources=(GUIDE,))
    assert notes(stand_in, "") != ()
