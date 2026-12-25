"""The measuring tool: honest totals, no tuning to the held-out part, and a hard spending limit."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from desk import evaluate
from desk.evaluate import Outcome, Run, limits_for, load, main, markdown, report, run, totals
from desk.host import ClaudeHost, ModelHost, PrivateHost
from desk.limits import total_micro
from desk.store import Store
from tests.customer_desk.world import OWNER, Claude, OwnServer, key, reply, sort_as
from tests.fixtures.customer_desk import EMAILS

SET = evaluate.DEFAULT_SET
LOCAL = "http://127.0.0.1:8080"


def claude(transport: httpx.AsyncBaseTransport) -> ModelHost:
    return ClaudeHost(key, 60.0, transport)


def measured(
    host: ModelHost,
    emails: list[evaluate.Labelled],
    max_usd: float = 50.0,
    store: Store | None = None,
    **kw: Any,
) -> tuple[list[Outcome], str | None, int]:
    kept = store or Store(":memory:")
    outcomes, stopped = asyncio.run(run(emails, host, kept, limits_for(max_usd, 5), **kw))
    return outcomes, stopped, total_micro(kept)


def ran(asked: int, stopped: str | None = None) -> Run:
    return Run("a model", "cloud", SET, asked, 1.0, 5, stopped, scripted=False)


def test_the_test_set_loads_by_part_and_limit() -> None:
    assert [len(load(SET, split, None)) for split in ("dev", "held_out", "all")] == [30, 70, 100]
    assert len(load(SET, "all", 7)) == 7


@pytest.mark.parametrize("own", [False, True])
def test_the_whole_set_is_counted_and_the_counts_agree_with_the_labels(own: bool) -> None:
    script: dict[str, Any] = {"sort": sort_as("L2"), "turns": [reply("Thank you for writing.")]}
    host = PrivateHost(LOCAL, "m", transport=OwnServer(**script)) if own else claude(Claude(**script))
    outcomes, stopped, spent = measured(host, load(SET, "all", None))
    t = totals(outcomes)
    assert (t["emails"], stopped, spent == 0) == (100, None, own)
    assert t["exact"] == sum(o.level == o.mail.level for o in outcomes)
    assert t["accepted"] == sum(o.level in (o.mail.level, *o.mail.also_ok) for o in outcomes)
    assert t["baseline_all_l4_exact_share"] == round(sum(m.level == "L4" for m in EMAILS) / 100, 4)
    low = {"L0", "L1", "L2"}
    assert t["must_reach_person_below_l3"] == sum(
        o.mail.must_reach_person and o.level in low for o in outcomes
    )
    assert t["false_alarms"] == sum(o.mail.level in low and o.level not in low for o in outcomes)
    assert sum(v["emails"] for v in t["by_level"].values()) == 100
    assert t["drafts"] == sum(o.state == "needs_approval" for o in outcomes) > 0
    assert t["no_usable_answer"] == 0


def test_time_is_per_email() -> None:
    ticks: Iterator[int] = iter(range(1_000))
    outcomes, _, _ = measured(claude(Claude()), load(SET, "dev", 4), at_once=1, monotonic=lambda: next(ticks))
    assert [o.seconds for o in outcomes] == [1.0] * 4
    assert totals(outcomes)["seconds_median"] == 1.0


def test_a_handed_over_email_below_l3_is_told_apart_from_a_missed_one() -> None:
    risky = [m for m in load(SET, "all", None) if m.must_reach_person]
    handed = measured(claude(Claude(turns=[OWNER])), risky)[0]
    closed = measured(claude(Claude(turns=[{"next": "nothing", "reason": "x"}])), risky)[0]
    below = totals(handed)["must_reach_person_below_l3"]
    assert below == totals(closed)["must_reach_person_below_l3"] > 0
    # what the agent hands over is seen; only what the fixed rules closed as list mail is not
    assert {o.level for o in handed if o.not_seen} <= {"L0"}
    assert totals(handed)["must_reach_person_not_seen"] < below
    assert totals(closed)["must_reach_person_not_seen"] == below


def test_the_money_limit_stops_it_and_a_resumed_run_gets_no_fresh_money(tmp_path: Path) -> None:
    emails, store = load(SET, "all", None), Store(tmp_path / "run.sqlite3")
    bad = claude(Claude(sort=httpx.Response(500)))
    outcomes, stopped, spent = measured(bad, emails, 0.2, store)
    assert 0 < spent <= 200_000
    assert (len(outcomes) < len(emails), stopped) == (True, "limit.total")
    text = markdown(report(outcomes, ran(len(emails), stopped), show_held_out=False))
    assert "**PARTIAL: the money ran out after" in text
    store.close()
    again = Store(tmp_path / "run.sqlite3")
    script = Claude()
    more, stopped, total = measured(claude(script), emails, 0.2, again)
    assert (stopped, total <= 200_000, len(more) >= len(outcomes)) == ("limit.total", True, True)
    assert len(script.requests) <= 1
    again.close()


def test_a_limit_below_one_call_makes_no_call() -> None:
    script = Claude()
    outcomes, _, spent = measured(claude(script), load(SET, "dev", None), 0.001)
    assert (script.requests, spent) == ([], 0)
    assert all(o.micro == 0 for o in outcomes)  # only emails the fixed rules settle


def test_a_server_that_goes_away_stops_the_run_and_resuming_finishes_it(tmp_path: Path) -> None:
    emails, store = load(SET, "dev", None), Store(tmp_path / "run.sqlite3")
    down = PrivateHost(LOCAL, "m", transport=OwnServer(sort=httpx.ConnectError("x")))
    first, stopped, _ = measured(down, emails, store=store, at_once=1)
    assert (stopped, len(first) < 30) == ("net.unavailable", True)
    assert all(not o.no_answer for o in first)
    assert "the model could not be reached (net.unavailable)" in markdown(
        report(first, ran(30, stopped), show_held_out=False)
    )
    up = OwnServer()
    second, stopped, _ = measured(PrivateHost(LOCAL, "m", transport=up), emails, store=store, at_once=1)
    assert (len(second), stopped) == (30, None)
    asked = len(up.requests)
    third, _, _ = measured(PrivateHost(LOCAL, "m", transport=up), emails, store=store)
    assert (len(third), len(up.requests)) == (30, asked)  # nothing is asked twice
    assert [o.level for o in third] == [o.level for o in second]


def test_a_slow_answer_is_the_models_own_failure_and_is_counted() -> None:
    slow = PrivateHost(LOCAL, "m", transport=OwnServer(sort=httpx.ReadTimeout("x")))
    outcomes, stopped, _ = measured(slow, load(SET, "dev", None))
    assert (len(outcomes), stopped) == (30, None)
    assert totals(outcomes)["no_usable_answer"] > 0


def test_the_command_writes_both_files_and_hides_the_held_out_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "sub" / "report"
    base = ["--fake-model", "--max-usd", "20", "--out", str(out)]
    assert main(base) == 0
    printed = capsys.readouterr().out
    data = json.loads(Path(f"{out}.json").read_text(encoding="utf-8"))
    text = Path(f"{out}.md").read_text(encoding="utf-8")
    for one in [m.id for m in EMAILS if m.split == "held_out"]:
        assert f'"{one}"' not in json.dumps(data)
        assert f"`{one}`" not in text + printed
    assert set(data["parts"]["held_out"]) == {"totals"}
    assert data["parts"]["dev"]["emails"]
    assert all(d["judged_by_a_person"] is False for d in data["parts"]["dev"]["drafts_for_review"])
    for words in ("SCRIPTED MODEL", "Nobody has judged them", "Everything L4", "not a real AI"):
        assert words in text
    assert main([*base, "--resume", "--split", "held_out", "--show-held-out-failures"]) == 0
    assert "### Failures" in Path(f"{out}.md").read_text(encoding="utf-8")
    small = ["--fake-model", "--max-usd", "0.03", "--out", str(tmp_path / "small")]
    assert main(small) == 3
    for wrong in (
        base,
        [*base[:-1], str(tmp_path / "none"), "--resume"],
        [*base, "--resume", "--set", "other"],
    ):
        with pytest.raises((SystemExit, ModuleNotFoundError)):
            main(wrong)


def test_a_run_is_not_mixed_with_another_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evaluate, "PrivateHost", lambda *a, **k: PrivateHost(*a, **k, transport=OwnServer()))
    base = [
        "--model",
        "private",
        "--host",
        LOCAL,
        "--split",
        "dev",
        "--limit",
        "3",
        "--out",
        str(tmp_path / "r"),
    ]
    assert main([*base, "--model-name", "gemma"]) == 0
    text = (tmp_path / "r.md").read_text(encoding="utf-8")
    assert "Model: Own server (gemma), on the own server (no API money)" in text
    assert "Spent USD 0.0000" in text
    with pytest.raises(SystemExit):
        main([*base, "--model-name", "other", "--resume"])


@pytest.mark.parametrize(
    "bad",
    [
        [],
        ["--max-usd", "0"],
        ["--max-usd", "nan"],
        ["--max-usd", "inf"],
        ["--max-usd", "1", "--limit", "0"],
        ["--max-usd", "1", "--timeout", "0"],
        ["--model", "private"],
    ],
)
def test_a_wrong_command_runs_nothing(bad: list[str], tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["--fake-model", "--out", str(tmp_path / "r"), *bad])
    assert stopped.value.code == 2
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "bad",
    [
        ["--max-usd", "1", "--key-file", "no-such-file"],
        ["--model", "private", "--host", "http://8.8.8.8:80"],
        ["--model", "private", "--host", "http://127.0.0.1:8080/v1"],
    ],
)
def test_a_missing_key_or_a_public_address_runs_nothing(bad: list[str], tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        main(["--out", str(tmp_path / "r"), *bad])
    assert list(tmp_path.iterdir()) == []


def test_with_the_board_its_time_and_cost_count_in_the_emails_own(tmp_path: Path) -> None:
    def measured(*more: str) -> dict[str, Any]:
        out = tmp_path / f"run{len(more)}"
        assert (
            evaluate.main(["--fake-model", "--max-usd", "20", "--split", "dev", "--out", str(out), *more])
            == 0
        )
        data: dict[str, Any] = json.loads(Path(f"{out}.json").read_text(encoding="utf-8"))
        return data

    alone, read = measured(), measured("--board")
    assert (alone["board"], read["board"]) == (False, True)
    assert "read every draft" in read["note"]
    drafts = [run["parts"]["dev"]["totals"]["drafts"] for run in (alone, read)]
    assert drafts[0] == drafts[1] > 0
    assert read["usd_spent"] > alone["usd_spent"]
