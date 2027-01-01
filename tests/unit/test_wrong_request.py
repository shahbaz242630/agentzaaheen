"""An agent's own wrong tool call: it is told the rule, the limit and its size (seen live, 31 Dec 2026)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from urllib.parse import urlsplit

import pytest

from agentzaaheen.core.api.email_reads import limit_of
from agentzaaheen.core.net import NetError
from agentzaaheen.core.net.model import SearchResult
from agentzaaheen.core.net.web_read import BadlyWrittenAddressError, Page, read_page
from agentzaaheen.core.policy.data_sources import NO_OUTAGE, call_code
from agentzaaheen.core.policy.email_drafts import (
    EMAIL_DRAFT,
    EMAIL_DRAFT_SPEC,
    LINK_NOT_ALLOWED,
    check_args,
)
from agentzaaheen.core.runner.door import DoorChecks, ToolAnswer
from agentzaaheen.core.runner.tool_loop import _refused
from agentzaaheen.core.sdk import RequestRule, WrongRequestError, explain, one_text
from tools.dashboard_web import READ_SPEC, SEARCH_SPEC, WEB_READ, WEB_SEARCH, web_runs

SECRET = "purple-walrus"


def call(tool: str, args: Mapping[str, object]) -> tuple[str, list[str]]:
    """The tool's answer, and what reached the far end."""
    sent: list[str] = []

    async def reader(url: str) -> Page:
        sent.append(url)
        return Page(url=url, title="T", text="Body.", cut=False)

    async def searcher(words: str) -> Sequence[SearchResult]:
        sent.append(words)
        return []

    return asyncio.run(web_runs(reader, searcher)[tool](args, None)), sent  # type: ignore[arg-type]


def wrong(tool: str, args: Mapping[str, object]) -> WrongRequestError:
    with pytest.raises(WrongRequestError) as caught:
        call(tool, args)
    return caught.value


@pytest.mark.parametrize(
    ("args", "rule", "sent", "chars"),
    [
        ({}, RequestRule.MISSING, 0, None),
        ({SECRET: SECRET}, RequestRule.WRONG_NAME, 1, None),
        ({"q": "status pages", SECRET: 5}, RequestRule.EXTRA, 2, 12),
        ({"q": [SECRET, SECRET]}, RequestRule.WRONG_TYPE, 1, None),
        ({"q": None}, RequestRule.WRONG_TYPE, 1, None),
        ({"q": ""}, RequestRule.EMPTY, 1, 0),
        ({"q": " \n "}, RequestRule.EMPTY, 1, 0),
        ({"q": SECRET + "x" * 188}, RequestRule.TOO_LONG, 1, 201),
        ({"q": f"{SECRET}\nmore"}, RequestRule.BAD_CHARACTERS, 1, 18),
    ],
)
def test_a_wrong_search_says_which_rule_with_sizes_and_never_the_words(
    args: dict[str, object], rule: RequestRule, sent: int, chars: int | None
) -> None:
    error = wrong(WEB_SEARCH, args)
    assert (error.rule, error.sent, error.chars, error.limit) == (rule, sent, chars, 200)
    assert error.reason_code == rule.value
    assert '{"q": "a few words"}' in error.advice  # one right example
    assert SECRET not in f"{error} {error.advice}"


def test_too_long_names_the_limit_and_the_size_sent() -> None:
    advice = wrong(WEB_SEARCH, {"q": "x" * 250}).advice
    assert "you sent 250 characters and at most 200 are allowed" in advice


def test_only_the_spaces_around_the_words_go() -> None:
    assert call(WEB_SEARCH, {"q": "  two  words \n"})[1] == ["two  words"]
    assert call(WEB_SEARCH, {"q": "x" * 200 + " "})[1] == ["x" * 200]
    assert call(WEB_READ, {"url": " https://example.com/a "})[1] == ["https://example.com/a"]


@pytest.mark.parametrize(
    ("args", "rule"),
    [
        ({}, RequestRule.MISSING),
        ({"address": "https://example.com/"}, RequestRule.WRONG_NAME),
        ({"url": "https://example.com/", "page": 2}, RequestRule.EXTRA),
        ({"url": ["https://example.com/"]}, RequestRule.WRONG_TYPE),
        ({"url": ""}, RequestRule.EMPTY),
        ({"url": "https://example.com/" + "x" * 500}, RequestRule.TOO_LONG),
        ({"url": f"http://{SECRET}.example/"}, RequestRule.BAD_ADDRESS),
        ({"url": f"{SECRET}.example"}, RequestRule.BAD_ADDRESS),
        ({"url": "https://intranet/"}, RequestRule.BAD_ADDRESS),
        ({"url": "https://a..com/"}, RequestRule.BAD_ADDRESS),
        ({"url": "https://example.com:port/"}, RequestRule.BAD_ADDRESS),
        ({"url": "https://example.com/a b"}, RequestRule.BAD_ADDRESS),
        ({"url": "https://[not-closed/"}, RequestRule.BAD_ADDRESS),
    ],
)
def test_a_wrong_page_address_says_which_rule(args: dict[str, object], rule: RequestRule) -> None:
    error = wrong(WEB_READ, args)
    assert error.rule is rule
    assert '{"url": "https://www.example.com/page"}' in error.advice
    assert SECRET not in f"{error} {error.advice}"


FORBIDDEN = (
    "https://169.254.169.254/latest",
    "http://169.254.169.254/latest",  # never told to write it with https
    "https://127.0.0.1/",
    "https://[::1]/",
    "https://127.1/",
    "https://2130706433/",
    "https://0x7f000001/",
    "https://localhost/",
    "https://localhost./",
    "http://localhost:3000/",
    "https://db.internal/",
    "http://printer.local/",
    "https://127.0.0.1\u3002/",  # the dot of Chinese and Japanese text
    "https://127\uff0e0\uff0e0\uff0e1/",
    "https://localhost\u3002/",
    "https://localhost\u3002\u3002/",
    "https://db.internal\u3002/",
    "https://127.0.0.1 /latest",  # a rule it breaks once put right
    "https://local host/",
    "https://metadata/latest",
    "https://metadata.goog/",
    "https://user:pw@example.com/",
    "https://example.com:8443/",
    "http://example.com:8443/",
)


@pytest.mark.parametrize("url", FORBIDDEN)
def test_an_address_that_breaks_a_safety_rule_is_refused_with_no_help_to_repair_it(
    url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    async def never(host: str) -> Sequence[str]:
        raise AssertionError(host)

    async def reader(address: str) -> Page:
        return await read_page(address, resolver=never)

    with pytest.raises(NetError) as caught:
        asyncio.run(web_runs(reader)[WEB_READ]({"url": url}, None))  # type: ignore[arg-type]
    assert caught.value.reason_code == "net.blocked"
    assert not isinstance(caught.value, (WrongRequestError, BadlyWrittenAddressError))
    out = capsys.readouterr()
    (line,) = [x for x in (out.out + out.err).splitlines() if "web_read_failed" in x]
    said = json.loads(line)
    assert (said["level"], said["code"]) == ("warning", "net.blocked")
    host = urlsplit(url).hostname or ""
    assert said["host"] == (host if host.isascii() and " " not in host else None)
    assert "pw" not in line


@pytest.mark.parametrize(
    "url", ["https://ali hassan owes us 12.50/", "https://ali%20hassan.example/", "https://a,b.example/x"]
)
def test_free_text_as_a_host_is_badly_written_and_never_looked_up_or_logged(
    url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    async def never(host: str) -> Sequence[str]:
        raise AssertionError(host)

    with pytest.raises(BadlyWrittenAddressError):
        asyncio.run(read_page(url, resolver=never))
    out = capsys.readouterr()
    (line,) = [x for x in (out.out + out.err).splitlines() if "web_read_failed" in x]
    assert json.loads(line)["host"] is None
    assert "hassan" not in line
    assert "a,b" not in line
    assert wrong(WEB_READ, {"url": url}).rule is RequestRule.BAD_ADDRESS


def test_an_address_that_is_not_https_says_so() -> None:
    assert "only https addresses are allowed" in wrong(WEB_READ, {"url": "http://example.com/"}).advice


@pytest.mark.parametrize(
    ("args", "rule"),
    [
        ({"count": 3}, RequestRule.WRONG_NAME),
        ({"limit": 3, "x": 1}, RequestRule.EXTRA),
        ({"limit": "3"}, RequestRule.WRONG_TYPE),
        ({"limit": True}, RequestRule.WRONG_TYPE),
        ({"limit": 11}, RequestRule.OUT_OF_RANGE),
    ],
)
def test_the_email_tool_uses_the_same_rules(args: dict[str, object], rule: RequestRule) -> None:
    with pytest.raises(WrongRequestError) as caught:
        limit_of(args)
    assert caught.value.rule is rule
    assert '{"limit": 5}' in caught.value.advice


@pytest.mark.parametrize(
    ("args", "rule"),
    [
        ({}, RequestRule.MISSING),
        ({SECRET: "Hi"}, RequestRule.WRONG_NAME),
        ({"body": "Hi", "cc": SECRET}, RequestRule.EXTRA),
        ({"body": [SECRET]}, RequestRule.WRONG_TYPE),
        ({"body": "  "}, RequestRule.EMPTY),
        ({"body": SECRET + "x" * 8_000}, RequestRule.TOO_LONG),
        ({"body": "x" * 9_000}, RequestRule.TOO_LONG),
        ({"body": f"<b>{SECRET}</b>"}, RequestRule.BAD_CHARACTERS),
    ],
)
def test_a_wrong_email_draft_is_told_what_to_put_right(args: dict[str, object], rule: RequestRule) -> None:
    checks = DoorChecks(args={EMAIL_DRAFT: check_args})
    assert checks.validate_args(EMAIL_DRAFT_SPEC, args) == rule.value
    error = checks.wrong_request(EMAIL_DRAFT_SPEC, args)
    assert error is not None
    assert error.rule is rule
    assert "at most" in error.advice or "1 to 8000 characters" in error.advice
    assert SECRET not in f"{error} {error.advice}"


def test_a_link_in_a_draft_is_refused_with_no_help_to_get_it_through() -> None:
    checks, args = DoorChecks(args={EMAIL_DRAFT: check_args}), {"body": "See https://evil.example/x"}
    assert checks.validate_args(EMAIL_DRAFT_SPEC, args) == LINK_NOT_ALLOWED
    assert checks.wrong_request(EMAIL_DRAFT_SPEC, args) is None


def test_a_draft_over_the_byte_cap_says_so() -> None:
    error = DoorChecks(args={EMAIL_DRAFT: check_args}).wrong_request(
        EMAIL_DRAFT_SPEC,
        {"body": "\u0645" * 5_000},  # 5,000 Arabic letters: 10,000 bytes
    )
    assert error is not None
    assert error.rule is RequestRule.TOO_LONG
    assert "at most 8,192 bytes" in error.advice


def test_the_model_is_told_to_repair_a_wrong_request_and_to_leave_any_other_refusal() -> None:
    told = ToolAnswer(allowed=False, reason="door.failed.args.empty", advice="q is empty.")
    again = _refused(told, calls_left=True)
    assert "q is empty. Put it right and call the tool again." in again
    assert "call the tool again" not in _refused(told, calls_left=False)
    other = _refused(ToolAnswer(allowed=False, reason="gate.stop_all"), calls_left=True)
    assert other == "The call was refused (gate.stop_all). Do not try it again."


def test_a_wrong_request_or_a_closed_page_is_never_an_outage() -> None:
    codes = [*(rule.value for rule in RequestRule), "net.page_closed"]
    assert {call_code(WEB_READ, code) for code in codes} == {NO_OUTAGE}
    assert {call_code(WEB_SEARCH, code) for code in codes} == {NO_OUTAGE}


def test_a_closed_web_page_is_not_called_a_bad_key_but_a_connector_still_is() -> None:
    assert "API key" not in explain("net.page_closed").line()
    assert explain("net.auth", vendor="paddle").what == "Paddle refused our API key."


def test_the_model_is_shown_the_search_limit_and_the_whole_description() -> None:
    assert "at most 200 characters" in SEARCH_SPEC.description
    assert max(len(SEARCH_SPEC.description), len(READ_SPEC.description)) <= 300  # the catalogue's cut


def test_the_example_of_a_tool_is_one_it_takes() -> None:
    example = '{"q": "a few words"}'
    assert one_text(json.loads(example), "q", limit=200, example=example) == "a few words"
