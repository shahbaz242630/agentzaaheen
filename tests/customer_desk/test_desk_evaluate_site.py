"""The website job's measuring tool: it counts what was planted, on websites whose outcome is plain."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import SecretStr

from desk import evaluate_site, site
from desk.evaluate_site import main, report, run, table
from desk.fake_model import FakeClaude
from desk.host import ClaudeHost
from tests.fixtures.customer_desk_sites.shape import Block, Fault, SiteCase, link, page, product
from tests.fixtures.customer_desk_sites.shape import table as price_list

LIST = (
    (
        "list.csv",
        price_list("item,size,price_aed", "Brass bell,small,20", "Brass bell,large,30", "Tin drum,,9"),
    ),
)


def shop(
    *faults: Fault,
    small: str = "20",
    to: str = "/shop/bells",
    down: bool = False,
    extra: tuple[Block, ...] = (),
) -> SiteCase:
    pages = (
        page("", "A shop", link("Bells", to)),
        page(
            "bells",
            "Bells",
            product("Brass bell", "small", small),
            product("Brass bell", "large", "30"),
            product("Tin drum", "", "9"),
            *extra,
        ),
    )
    return SiteCase("a", "t", "w", pages, LIST, faults, {"/shop/bells": 503} if down else {})


def test_a_found_price_with_its_right_fix_and_a_product_in_no_list() -> None:
    wrong = Fault("price", "/shop/bells", "Brass bell", "small", "20.00")
    unlisted = Fault("not_in_list", "/shop/bells", "Steel drum")
    data = report(run([shop(wrong, unlisted, small="25", extra=(product("Steel drum", "", "8"),))]), "x")
    assert data["totals"] == {"planted": 2, "found": 2, "right_fix": 2, "only_counted": 0}
    assert (data["false_alarms"], data["prices"], data["prices_compared"]) == (0, 4, 3)
    nowhere = report(run([shop(Fault("link", "/shop/", "Bells"))]), "x")
    assert "MISSED a: link, Bells" in table(nowhere)


def test_what_nobody_planted_is_a_false_alarm_and_another_price_is_a_wrong_fix() -> None:
    assert report(run([shop(small="25")]), "x")["sound_websites_with_a_false_alarm"] == 1
    other = Fault("price", "/shop/bells", "Brass bell", "small", "21")
    data = report(run([shop(other, small="25")]), "x")
    assert (data["totals"]["found"], data["totals"]["right_fix"], data["false_alarms"]) == (1, 0, 0)
    assert "WRONG FIX a" in table(data)


def test_a_page_that_is_down_is_told_and_the_website_is_itself_again_afterwards() -> None:
    real = site.answer
    data = report(run([shop(Fault("page_down", "/shop/bells"), down=True)]), "x")
    assert (data["totals"]["found"], data["totals"]["right_fix"]) == (1, 1)
    assert site.answer is real


def test_the_command_writes_the_whole_set(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--out", str(tmp_path / "sites")]) == 0
    data = json.loads((tmp_path / "sites.json").read_text(encoding="utf-8"))
    assert (data["websites"], data["sound_websites"], data["ai_model"]) == (40, 15, None)
    assert data["totals"]["planted"] == sum(len(one["faults"]) for one in data["sites"])
    assert "no AI model" in capsys.readouterr().out


def test_a_fault_that_was_seen_but_not_put_right_says_so() -> None:
    no_page = shop(Fault("link", "/shop/", "Bells", fix="/shop/bells"), to="/shop/nothing-alike-zzz")
    data = report(run([no_page]), "x")
    assert (data["totals"]["found"], data["totals"]["right_fix"]) == (1, 0)
    assert "NO FIX OFFERED a: Bells: None (right: /shop/bells)" in table(data)


def claude(tmp_path: Path, *more: str) -> list[str]:
    return ["--out", str(tmp_path / "sites"), "--model", "claude", *more]


@pytest.mark.parametrize(
    ("more", "typed", "why"),
    [
        ((), "", "needs --max-usd above 0"),
        (("--max-usd", "0"), "", "needs --max-usd above 0"),
        (("--max-usd", "nan"), "", "needs --max-usd above 0"),
        (("--max-usd", "1", "--key-stdin"), "\n", "no key on the standard input"),
        (("--max-usd", "1", "--key-file", "no-such-file"), "", "the key file is missing or empty"),
    ],
)
def test_without_a_limit_or_a_key_nothing_is_sent_or_written(
    more: tuple[str, ...], typed: str, why: str, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr(sys, "stdin", io.StringIO(typed))
    monkeypatch.setattr(evaluate_site, "run", lambda *_: pytest.fail("the work began"))
    with pytest.raises(SystemExit) as stopped:
        main(claude(tmp_path, *more))
    assert stopped.value.code == 2
    assert why in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("way", ["stdin", "file"])
def test_the_key_reaches_only_claudes_door_and_the_limit_is_kept(
    way: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    planted, seen = "planted-key-canary", []

    def stand_in(key: Callable[[], SecretStr], timeout_s: float) -> ClaudeHost:
        seen.append(key().get_secret_value())
        return ClaudeHost(key, timeout_s, FakeClaude(0.0))

    monkeypatch.setattr(evaluate_site, "ClaudeHost", stand_in)
    monkeypatch.setattr(evaluate_site, "load", lambda _: [shop()])
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{planted}\n"))
    file = tmp_path / "key"
    file.write_text(planted, encoding="utf-8")
    given = ("--key-stdin",) if way == "stdin" else ("--key-file", str(file))
    # So little money that not one call fits: the rules go on alone, and the report says it is not whole.
    assert main(claude(tmp_path, "--max-usd", "0.000001", *given)) == 3
    data = json.loads((tmp_path / "sites.json").read_text(encoding="utf-8"))
    assert (data["partial"], data["usd_spent"], data["prices_compared"]) == (True, 0, 3)
    assert seen == [planted]
    printed = capsys.readouterr()
    assert "**PARTIAL" in printed.out
    assert planted not in printed.out + printed.err + json.dumps(data)


def test_the_tool_is_kept_out_of_the_image() -> None:
    root = Path(evaluate_site.__file__).parents[3]
    rules = (root / "apps/customer-desk/deploy/Dockerfile.dockerignore").read_text(encoding="utf-8")
    assert "apps/customer-desk/desk/evaluate_site.py" in rules.splitlines()


@pytest.mark.parametrize("tool", ["evaluate", "evaluate_site"])
def test_each_tool_starts_as_a_file_from_the_repository_root(tool: str) -> None:
    root = Path(evaluate_site.__file__).parents[3]
    command = [sys.executable, f"apps/customer-desk/desk/{tool}.py", "--help"]
    assert subprocess.run(command, cwd=root, capture_output=True, check=False).returncode == 0  # noqa: S603  # our own file
