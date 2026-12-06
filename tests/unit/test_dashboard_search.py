"""``web.search``'s order of services (Exa, Tavily, our SearXNG) and their monthly counts (F15).

No real network: each service is a fake, or an ``httpx.MockTransport`` playing Exa and Tavily.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.model import SearchResult
from agentzaaheen.core.net.web_search import EXA_HOST, TAVILY_HOST
from tools.dashboard_search import (
    EXA_MONTHLY_CAP,
    TAVILY_MONTHLY_CAP,
    USAGE_FILE,
    SearchChain,
    SearchUsage,
    Service,
    Taken,
    add_search_options,
    caps_usable,
    search_chain,
)

WORDS = "status pages"
HIT = SearchResult("Cachet", "https://cachethq.io/", "Status page.")
DECEMBER = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime = DECEMBER) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Fake:
    """A search service that answers, or fails with ``fails``; it remembers each call."""

    def __init__(self, found: Sequence[SearchResult] = (HIT,), fails: NetErrorCode | None = None) -> None:
        self.found = list(found)
        self.fails = fails
        self.calls: list[str] = []

    async def search(self, words: str) -> Sequence[SearchResult]:
        self.calls.append(words)
        if self.fails is not None:
            raise NetError(self.fails, "fake failure", status=503).at("fake", 1, 1)
        return self.found


def _chain(
    tmp_path: Path,
    exa: Fake | None,
    tavily: Fake | None,
    ours: Fake | None,
    *,
    clock: Clock | None = None,
    caps: tuple[int, int] = (2, 2),
) -> SearchChain:
    usage = SearchUsage(tmp_path / "usage.json", clock or Clock())
    return SearchChain(
        [
            Service("exa", None if exa is None else exa.search, caps[0], "no_key"),
            Service("tavily", None if tavily is None else tavily.search, caps[1], "no_key"),
            Service("searxng", None if ours is None else ours.search, None, "no_private_search_host"),
        ],
        usage,
    )


def _events(err: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in err.splitlines() if line.startswith("{")]


def _saved(tmp_path: Path) -> object:
    return json.loads((tmp_path / "usage.json").read_text(encoding="utf-8"))


# ---- the order


def test_exa_answers_first_and_nothing_else_is_asked(tmp_path: Path) -> None:
    exa, tavily, ours = Fake(), Fake(), Fake()
    assert asyncio.run(_chain(tmp_path, exa, tavily, ours).search(f" {WORDS} ")) == [HIT]
    assert (exa.calls, tavily.calls, ours.calls) == ([WORDS], [], [])
    assert _saved(tmp_path) == {"month": "2026-12", "used": {"exa": 1}}


@pytest.mark.parametrize(
    "code",
    [
        NetErrorCode.TIMEOUT,
        NetErrorCode.UNAVAILABLE,
        NetErrorCode.RATE_LIMITED,
        NetErrorCode.SERVER_ERROR,
        NetErrorCode.BAD_RESPONSE,
        NetErrorCode.AUTH,
    ],
)
def test_a_failing_service_is_passed_over_for_the_next(
    tmp_path: Path, code: NetErrorCode, capsys: pytest.CaptureFixture[str]
) -> None:
    exa, tavily, ours = Fake(fails=code), Fake(fails=code), Fake()
    assert asyncio.run(_chain(tmp_path, exa, tavily, ours).search(WORDS)) == [HIT]
    assert (len(exa.calls), len(tavily.calls), len(ours.calls)) == (1, 1, 1)
    moved = [e for e in _events(capsys.readouterr().err) if e["event"] == "web_search_moved_on"]
    assert [(e["source"], e["code"]) for e in moved] == [("exa", code.value), ("tavily", code.value)]
    assert _saved(tmp_path) == {"month": "2026-12", "used": {"exa": 1, "tavily": 1}}  # sent, so counted


def test_with_no_keys_only_our_own_search_is_asked_as_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ours = Fake()
    assert asyncio.run(_chain(tmp_path, None, None, ours).search(WORDS)) == [HIT]
    assert ours.calls == [WORDS]
    off = [e for e in _events(capsys.readouterr().err) if e["event"] == "web_search_service_off"]
    assert [(e["source"], e["reason"]) for e in off] == [("exa", "no_key"), ("tavily", "no_key")]
    assert not (tmp_path / "usage.json").exists()  # our own search is never counted


def test_when_every_service_fails_the_search_fails_plainly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    chain = _chain(tmp_path, Fake(fails=NetErrorCode.TIMEOUT), None, Fake(fails=NetErrorCode.UNAVAILABLE))
    with pytest.raises(NetError) as caught:
        asyncio.run(chain.search(WORDS))
    assert caught.value.net_code is NetErrorCode.UNAVAILABLE  # the last service's reason
    assert _events(capsys.readouterr().err)[-1]["event"] == "web_search_none_answered"


def test_with_nothing_usable_the_search_says_no_service_could_be_used(tmp_path: Path) -> None:
    with pytest.raises(NetError) as caught:
        asyncio.run(_chain(tmp_path, None, None, None).search(WORDS))
    assert caught.value.net_code is NetErrorCode.UNAVAILABLE


@pytest.mark.parametrize("words", ["", "   ", "a" * 201, "line\nbreak"])
def test_odd_words_are_refused_once_and_nothing_is_counted(tmp_path: Path, words: str) -> None:
    exa, ours = Fake(), Fake()
    with pytest.raises(NetError) as caught:
        asyncio.run(_chain(tmp_path, exa, None, ours).search(words))
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert (exa.calls, ours.calls) == ([], [])
    assert not (tmp_path / "usage.json").exists()


def test_the_words_are_never_logged(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    chain = _chain(tmp_path, Fake(fails=NetErrorCode.TIMEOUT), None, Fake(fails=NetErrorCode.TIMEOUT))
    with pytest.raises(NetError):
        asyncio.run(chain.search("orchid quantum zebra"))
    err = capsys.readouterr().err
    assert "web_search_moved_on" in err
    assert "orchid" not in err


# ---- the monthly counts


def test_a_service_at_its_allowance_is_passed_over_until_the_month_ends(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()
    exa, tavily = Fake(), Fake()
    chain = _chain(tmp_path, exa, tavily, None, clock=clock, caps=(2, 5))
    for _ in range(4):
        asyncio.run(chain.search(WORDS))
    assert (len(exa.calls), len(tavily.calls)) == (2, 2)
    used = [e for e in _events(capsys.readouterr().err) if e["event"] == "web_search_allowance_used"]
    assert [(e["source"], e["count"], e["allowance"]) for e in used] == [("exa", 2, 2), ("exa", 2, 2)]
    clock.now = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)  # a new calendar month (UTC): counts start again
    asyncio.run(chain.search(WORDS))
    assert len(exa.calls) == 3
    assert _saved(tmp_path) == {"month": "2027-01", "used": {"exa": 1}}


def test_a_zero_allowance_never_sends(tmp_path: Path) -> None:
    exa, ours = Fake(), Fake()
    asyncio.run(_chain(tmp_path, exa, None, ours, caps=(0, 0)).search(WORDS))
    assert (exa.calls, ours.calls) == ([], [WORDS])


def test_the_month_is_the_utc_month(tmp_path: Path) -> None:
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    dubai_new_year = datetime(2027, 1, 1, 2, 0, tzinfo=ZoneInfo("Asia/Dubai"))  # still 31 Dec in UTC
    usage = SearchUsage(tmp_path / "usage.json", Clock(dubai_new_year))
    asyncio.run(usage.take("exa", 5))
    assert _saved(tmp_path) == {"month": "2026-12", "used": {"exa": 1}}


def test_the_counts_survive_a_restart(tmp_path: Path) -> None:
    first = SearchUsage(tmp_path / "usage.json", Clock())
    assert asyncio.run(first.take("exa", 2)) == (Taken.YES, 1)
    assert asyncio.run(first.take("exa", 2)) == (Taken.YES, 2)
    again = SearchUsage(tmp_path / "usage.json", Clock())  # a new dashboard process
    assert asyncio.run(again.take("exa", 2)) == (Taken.USED_UP, 2)
    assert asyncio.run(again.take("tavily", 2)) == (Taken.YES, 1)
    assert not (tmp_path / "usage.json.tmp").exists()  # the side file was swapped in


def test_many_searches_at_once_never_pass_the_allowance(tmp_path: Path) -> None:
    usage = SearchUsage(tmp_path / "usage.json", Clock())

    async def many() -> list[tuple[Taken, int]]:
        return list(await asyncio.gather(*(usage.take("exa", 5) for _ in range(20))))

    taken = asyncio.run(many())
    assert sum(t is Taken.YES for t, _ in taken) == 5
    assert _saved(tmp_path) == {"month": "2026-12", "used": {"exa": 5}}


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[1, 2]",
        '{"month": "2026-12"}',
        '{"month": 12, "used": {}}',
        '{"month": "2026-12", "used": {"exa": -1}}',
        '{"month": "2026-12", "used": {"exa": "3"}}',
        '{"month": "2026-12", "used": {"exa": true}}',
    ],
)
def test_a_count_we_cannot_trust_stops_the_outside_services_but_not_our_own(
    tmp_path: Path, text: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "usage.json").write_text(text, encoding="utf-8")
    exa, ours = Fake(), Fake()
    assert asyncio.run(_chain(tmp_path, exa, None, ours).search(WORDS)) == [HIT]
    assert (exa.calls, ours.calls) == ([], [WORDS])
    events = _events(capsys.readouterr().err)
    assert any(e["event"] == "web_search_usage_unreadable" and e["action"] == "read" for e in events)
    assert (tmp_path / "usage.json").read_text(encoding="utf-8") == text  # never overwritten


def test_a_count_that_cannot_be_saved_is_not_sent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The swap-in fails (a full disk, a locked file): the same on Windows and Linux. (A file where the
    # folder should be fails the *read* on Linux but only the save on Windows, so it is not used here.)
    def refuse(self: Path, target: Path) -> Path:
        raise OSError("the disk is full")

    monkeypatch.setattr(Path, "replace", refuse)
    usage = SearchUsage(tmp_path / "usage.json", Clock())
    assert asyncio.run(usage.take("exa", 5)) == (Taken.UNREADABLE, 0)
    assert not (tmp_path / "usage.json").exists()  # nothing half-written in its place
    events = _events(capsys.readouterr().err)
    assert [(e["event"], e["action"]) for e in events] == [("web_search_usage_unreadable", "saved")]


# ---- the dashboard's options


def _ns(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_search_options(parser)
    return parser.parse_args(list(argv))


def test_the_defaults_are_under_the_free_tiers() -> None:
    ns = _ns()
    assert (ns.exa_monthly_cap, ns.tavily_monthly_cap) == (EXA_MONTHLY_CAP, TAVILY_MONTHLY_CAP) == (1000, 900)
    assert ns.exa_key_env is None
    assert ns.tavily_key_env is None
    assert caps_usable(ns)


@pytest.mark.parametrize("argv", [["--exa-monthly-cap", "-1"], ["--tavily-monthly-cap", "100001"]])
def test_an_odd_cap_stops_the_start(argv: list[str]) -> None:
    assert not caps_usable(_ns(*argv))


def test_without_keys_or_our_server_there_is_no_web_search(tmp_path: Path) -> None:
    ns = _ns("--search-usage", str(tmp_path / "u.json"))
    assert search_chain(ns, {}, None, clock=Clock()) is None


def test_without_keys_only_our_search_is_in_the_chain(tmp_path: Path) -> None:
    ours = Fake()
    chain = search_chain(_ns("--search-usage", str(tmp_path / "u.json")), {}, ours.search, clock=Clock())
    assert chain is not None
    assert [(s.name, s.search is not None) for s in chain.services] == [
        ("exa", False),
        ("tavily", False),
        ("searxng", True),
    ]


def test_an_empty_or_odd_key_leaves_that_service_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ns = _ns(
        "--exa-key-env", "EXA_K", "--tavily-key-env", "TAV_K", "--search-usage", str(tmp_path / "u.json")
    )
    assert search_chain(ns, {"EXA_K": "  ", "TAV_K": "has space"}, None, clock=Clock()) is None
    out = capsys.readouterr().out
    assert "EXA_K holds no usable exa key" in out
    assert "has space" not in out


EXA_KEY = "exa-" + "z" * 20  # built here, never a real key
TAVILY_KEY = "tvly-" + "z" * 20  # built here, never a real key


def test_the_keys_reach_only_their_own_service_in_order_and_never_a_log_or_print(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, dict(request.headers)))
        if request.url.host == EXA_HOST:
            return httpx.Response(429)
        return httpx.Response(200, json={"results": [{"url": HIT.url, "title": HIT.title, "content": "x"}]})

    ns = _ns(
        "--exa-key-env",
        "EXA_K",
        "--tavily-key-env",
        "TAV_K",
        "--search-usage",
        str(tmp_path / "u.json"),
    )
    env = {"EXA_K": EXA_KEY, "TAV_K": TAVILY_KEY}
    chain = search_chain(ns, env, None, clock=Clock(), transport=httpx.MockTransport(handle))
    assert chain is not None
    found = asyncio.run(chain.search(WORDS))
    assert [r.url for r in found] == [HIT.url]
    assert [host for host, _ in seen] == [EXA_HOST, TAVILY_HOST]
    assert seen[0][1]["x-api-key"] == EXA_KEY
    assert TAVILY_KEY not in json.dumps(seen[0][1])
    assert seen[1][1]["authorization"] == f"Bearer {TAVILY_KEY}"
    assert EXA_KEY not in json.dumps(seen[1][1])
    captured = capsys.readouterr()
    for text in (captured.out, captured.err, (tmp_path / "u.json").read_text(encoding="utf-8")):
        assert EXA_KEY not in text
        assert TAVILY_KEY not in text
        assert WORDS not in text
    assert "web.search tries exa, then tavily." in captured.out
    assert json.loads((tmp_path / "u.json").read_text(encoding="utf-8"))["used"] == {"exa": 1, "tavily": 1}


def test_the_counts_live_in_the_laptops_own_agentzaaheen_folder() -> None:
    # The logs and the start script live in %LOCALAPPDATA%\AgentZaaheen (no space): one folder, not two.
    assert USAGE_FILE.parts[-3:] == ("AgentZaaheen", "search", "usage.json")
