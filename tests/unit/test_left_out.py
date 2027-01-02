"""An answer that leaves work out with calls left, and a writer that gives up on its own product."""

from __future__ import annotations

import pytest

from agentzaaheen.core.policy.data_sources import RunRecord
from agentzaaheen.core.runner.door import ToolAnswer
from agentzaaheen.core.runner.left_out import (
    BRIEF_ONLY,
    FROM_BRIEF,
    go_on,
    leaves_out,
    limit_note,
    not_found_on_web,
    says_limit,
)
from tests.unit.test_agent_quality import _spec
from tests.unit.test_sent_back_not_declined import BACK, CALL, CodeDoor, run

LEFT = (
    "```answer\ntitle: One read\nsources: none\nI read one change (GitHub). I could not review the remaining "
    "ones because I have reached the limit of 6 tool calls.\n```"
)
FULL = "```answer\ntitle: Two read\nsources: none\nBoth changes are fine (GitHub).\n```"


@pytest.mark.parametrize(
    "text",
    [
        "because I have reached the limit of 6 tool calls per response",
        "The tool call limit was reached, and I hit the tool-call limit.",
        "I ran out of tool calls.",
        "There are no more tool calls available.",
        "I have used all of my tool calls",
        "I have no tool calls left.",
        "I don't have any tool calls left.",
        "I have used 6 of 6 tool calls.",
        "My tool calls are used up.",
        "The maximum number of tool calls was reached.",
        "I could not review the rest due to the tool call limit.",
    ],
)
def test_a_limit_of_tool_calls_is_read(text: str) -> None:
    assert says_limit(text)


@pytest.mark.parametrize(
    "text",
    [
        "The backend reached its limit of 10,000 API calls.",
        "Due to a failed call the number is not known.",
        "No limit was reached.",
        "I made 6 tool calls.",
        "I have used 2 of 6 tool calls.",
        "Our customers hit the tool call limit.",
        "I read that the Pro plan runs out of tool calls after a day.",
        "We did not exceed the limit of 6 tool calls.",
        "I did not reach the limit of tool calls.",
        "On the free plan users hit the tool call limit quickly.",
        "The server reached its limit of 500 tool calls per day.",
    ],
)
def test_other_limits_are_not(text: str) -> None:
    assert not says_limit(text)


def test_work_left_out_is_read() -> None:
    assert leaves_out("I have not reviewed the other 12 open pull requests.")
    assert leaves_out("I read 1 of 13; 12 were not reviewed.")
    assert leaves_out("The remaining pages were not opened.")
    assert leaves_out("I did not read 2 open pull requests.")
    assert leaves_out("I haven't opened the other pages.")
    for fine in (
        "The build did not open 2.",
        "I could not open the page: it answered 404.",
        "We do not check more than 30 days back.",
        "We cannot open accounts for users under 18.",
        "I have not opened a PR in 30 days.",
        "The remaining 2 pull requests are not open any more.",
        "The other site is not open to visitors on Friday.",
        "The form does not check the other field.",
        "The other domains are not checked by our monitor.",
        "#38 was not read.",
        "PR 38 was not read.",
        "Pull request 38 was not reviewed.",
        "I did not read #38 changes.",
    ):
        assert not leaves_out(fine)
    assert not leaves_out("Every open change was reviewed. No other service is connected.")


def test_the_run_goes_on_once_and_the_board_sees_its_calls() -> None:
    result, model = run([CALL, LEFT, CALL, FULL], handed=BACK)
    told = model.told[2]
    assert told.startswith("No limit stopped you. You made 1 of your 6 tool calls, so 5 can still be made")
    assert "up to 2 of them" in told
    assert result.findings[0].title == "Two read"
    assert RunRecord.of(e.metric_id for e in result.findings[0].evidence).calls == (2, 6)


def test_a_limit_still_claimed_is_noted_and_the_answer_kept() -> None:
    result, _ = run([CALL, LEFT, LEFT], handed=BACK)
    assert "That is not so: it made 1 of 6." in result.findings[0].body


def test_nothing_is_asked_when_no_call_is_left() -> None:
    assert go_on("I have reached the limit of 6 tool calls.", 6, 6) == ""
    assert limit_note("I have reached the limit of 6 tool calls.", 6, 6) == ""


def test_what_a_tool_gave_is_kept_with_the_finding(monkeypatch: pytest.MonkeyPatch) -> None:
    async def use(*_: object, **__: object) -> ToolAnswer:
        return ToolAnswer(allowed=True, text="coverage 91.25")

    monkeypatch.setattr(CodeDoor, "use", use)
    said = "```answer\ntitle: Cover\nsources: none\nCoverage is 91.25%, not 64% (GitHub).\n```"
    result, _ = run([CALL, said], scheduled=True)
    record = RunRecord.of(e.metric_id for e in result.findings[0].evidence)
    assert record.figures == {"github.read": ("91.25%",)}
    assert record.unseen == ("64%",)


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("the search results provided do not contain information about the product", True),
        ("I cannot find the product on the public web to verify it", True),
        ("I could not find information about the product.", True),
        ("The web search returned only unrelated companies.", True),
        ("Writing emails is not my job; the support agent should do it.", False),
        ("Search Console is not connected.", False),
        ("Search Console does not show any data.", False),
        ("I cannot verify the payment online.", False),
        ("The web site is not connected.", False),
        ("Writing about search engines is not my job.", False),
        ("No new topic: the web site already covers it, nothing to add.", False),
    ],
)
def test_a_product_not_found_on_the_web_is_told_apart(reason: str, expected: bool) -> None:
    assert not_found_on_web(reason) is expected


def test_a_writer_that_does_not_find_its_product_is_sent_to_the_brief() -> None:
    gone = "```answer\ndeclined: The search results do not contain the product Blue Lamp.\n```"
    result, model = run([CALL, gone, FULL], scheduled=True, brief="Blue Lamp is a reading app.")
    assert model.told[2] == FROM_BRIEF
    assert not result.declined


def test_a_text_from_the_brief_does_not_say_it_rests_on_the_web(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(CodeDoor, "tools", (_spec("web.search"), _spec("web.read")))
    look = '```tool\nname: web.search\nargs: {"q": "Blue Lamp"}\n```'
    gone = "```answer\ndeclined: The search results do not contain the product Blue Lamp.\n```"
    text = "```answer\ntitle: Read at night\nsources: none\nBlue Lamp is a reading app.\n```"
    result, _ = run([look, gone, text, text], scheduled=True, brief="Blue Lamp is a reading app.")
    assert BRIEF_ONLY in result.findings[0].body
    assert "rest on search excerpts" not in result.findings[0].body


def test_a_good_answer_is_never_lost_to_a_decline_after_it() -> None:
    gone = "```answer\ndeclined: There is nothing more to read.\n```"
    result, _ = run([CALL, LEFT, gone], scheduled=True)
    assert not result.declined
    assert result.findings[0].title == "One read"


def test_an_unchecked_first_answer_never_replaces_an_honest_decline() -> None:
    made_up = "```answer\ntitle: Sales rose\nsources: none\nSales rose to 480 orders (GitHub).\n```"
    gone = "```answer\ndeclined: The numbers this needs are not there.\n```"
    result, _ = run([made_up, CALL, gone, gone], scheduled=True)
    assert "480" not in result.findings[0].body
    assert result.declined
