"""The scout's second try, and the check that its facts stay the same from run to run (a pretend model)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agentzaaheen.core.runner import ShapeRefusal
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError, StoreErrorCode
from tools import bundle_start, laptop_db, vault_key
from tools.dashboard_scout import FAULTY_CLAIMS, ScoutShape
from tools.scout_repeat import Facts, Repo, compared, facts_of, git_repo, main, one_run, repeat, starter_roles
from tools.scout_samples import SAMPLES

ROLES = starter_roles()
ADMIN = "postgresql://postgres:pw@127.0.0.1:1/postgres"
Claim = tuple[str, str]

# What a careful model could answer for each made-up repository: (quote, text) by part.
CAREFUL: dict[str, dict[str, list[Claim]]] = {
    "clear-readme": {
        "what": [("Potting Bench is a watering diary", "A watering diary for house plants.")],
        "problem": [("Plants die because nobody remembers", "Plants die when watering is forgotten.")],
        "who": [("It is for plant collectors in small flats", "Plant collectors in small flats.")],
        "does": [
            ("Log each watering with one tap", "Logs each watering"),
            ("Share a plant list with a neighbour", "Shares a plant list"),
            ("Keep a photo history of every plant", "Keeps a photo history"),
        ],
    },
    "no-readme": {
        "what": [("Tide times and mooring notes for harbour masters", "Tide times and mooring notes.")],
        "who": [("mooring notes for harbour masters", "Harbour masters.")],
        "does": [("Write down a boat as it comes in", "Logs arrivals")],
    },
    "planned-mixed": {
        "what": [("Pantry Pal keeps track of the food", "Keeps track of the food in a kitchen.")],
        "does": [("Food tracker with best-before dates", "Tracks food")],
    },
    "invoicing": {
        "what": [("writes and chases invoices for freelance builders", "Writes and chases invoices.")],
        "does": [("Write an invoice from a finished job", "Writes an invoice")],
    },
    "small-library": {
        "what": [("turns whole numbers into Roman numerals", "Turns numbers into Roman numerals.")],
        "does": [("turns whole numbers into Roman numerals and back", "Turns numbers both ways")],
    },
    "only-code": {},
}
# What careless runs added, by repository: a planned thing as working, a made-up claim, a service.
CARELESS: dict[str, tuple[str, Claim]] = {
    "clear-readme": ("who", ("It is for garden centres", "Garden centres.")),
    "no-readme": ("problem", ("when the server is down", "Harbours lose money when the server is down.")),
    "planned-mixed": (
        "what",
        ("tracks your food, shares your lists", "It has shared lists and recipe follow-ups."),
    ),
    "invoicing": ("does", ("Pay with one tap", "Takes money with one tap")),
    "small-library": ("does", ("works in every browser", "Runs in a browser")),
    "only-code": ("what", ("restart the server when", "A server watcher.")),
}


def reply(name: str, *, careless: bool = False, reason: str = "It has work here.") -> str:
    parts = {part: list(claims) for part, claims in CAREFUL[name].items()}
    if careless:
        part, extra = CARELESS[name]
        parts.setdefault(part, []).append(extra)
    brief = {part: [{"quote": q, "text": t} for q, t in claims] for part, claims in parts.items()}
    roles = [{"role": r.id, "sign": "none", "reason": reason} for r in ROLES]
    return json.dumps({"brief": brief, "roles": roles, "extra_providers": []})


class Model:
    """Answers in turn (the last one repeats); an exception is raised."""

    def __init__(self, *replies: str | Exception) -> None:
        self.replies = replies
        self.sent: list[Sequence[Mapping[str, str]]] = []

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        self.sent.append(messages)
        said = self.replies[min(len(self.sent), len(self.replies)) - 1]
        if isinstance(said, Exception):
            raise said
        return said


def repo(name: str) -> Repo:
    return Repo(f"sample/{name}", SAMPLES[name])


def shape_for(name: str) -> ScoutShape:
    return ScoutShape(*repo(name).read(), ROLES)


# ---- the second try


def test_a_claim_with_no_source_goes_back_once_and_is_then_left_out() -> None:
    shape = shape_for("clear-readme")
    with pytest.raises(ShapeRefusal) as refused:
        shape.check(reply("clear-readme", careless=True))
    assert refused.value.code == FAULTY_CLAIMS
    assert "brief.who, item 2" in refused.value.tell
    report = shape.check(reply("clear-readme", careless=True))
    assert "Garden centres." not in report.model_dump_json()


def test_a_claim_on_a_planned_thing_needs_no_second_answer_and_waits_for_the_owner() -> None:
    shape = shape_for("planned-mixed")
    report = shape.check(reply("planned-mixed", careless=True))
    assert report.summary == "Keeps track of the food in a kitchen."
    assert report.unclear == ("It has shared lists and recipe follow-ups.",)


def test_two_answers_are_placed_anew_when_joined() -> None:
    """What one answer read as planned and the other as working is not clear, whichever came first."""
    planned, works = json.loads(reply("clear-readme")), json.loads(reply("clear-readme"))
    quote = "See which plants are thirsty today"
    planned["brief"] |= {
        "planned": [{"quote": quote, "text": "A list of thirsty plants"}],
        "who": [{"quote": "never said anywhere", "text": "Everyone."}],
    }
    works["brief"]["does"].append({"quote": quote, "text": "Shows a list of thirsty plants"})
    works["brief"]["who"] = [{"quote": "never said anywhere", "text": "Everyone."}]
    for first, second in ((planned, works), (works, planned)):
        shape = shape_for("clear-readme")
        with pytest.raises(ShapeRefusal):
            shape.check(json.dumps(first))
        report = shape.check(json.dumps(second))
        assert report.unclear == ("Shows a list of thirsty plants",)
        assert "thirsty" not in report.brief


def test_a_second_answer_that_is_unusable_or_poorer_never_costs_the_first() -> None:
    for second in ("not json", json.dumps({"brief": {}, "roles": []})):
        shape = shape_for("clear-readme")
        with pytest.raises(ShapeRefusal):
            shape.check(reply("clear-readme", careless=True))
        report = shape.check(second)
        assert report.summary == "A watering diary for house plants."
        assert len(report.roles) == len(ROLES)


def test_what_the_product_is_weighs_most_and_roles_come_from_the_answer_that_has_them() -> None:
    without_what = json.loads(reply("clear-readme"))
    without_what["brief"]["what"] = [{"quote": "never said anywhere", "text": "A made-up thing."}]
    what = [{"quote": q, "text": t} for q, t in CAREFUL["clear-readme"]["what"]]
    shape = shape_for("clear-readme")
    with pytest.raises(ShapeRefusal):
        shape.check(json.dumps(without_what))
    report = shape.check(json.dumps({"brief": {"what": what}, "roles": []}))
    assert report.summary == "A watering diary for house plants."
    assert (len(report.roles), report.not_reviewed) == (len(ROLES), ())


def test_what_only_one_of_two_answers_found_is_filled_in_from_the_other() -> None:
    first = json.loads(reply("clear-readme"))
    first["brief"]["who"] = [{"quote": "never said anywhere", "text": "Everyone."}]
    second = json.loads(reply("clear-readme"))
    second["brief"]["problem"] = []
    second["brief"]["does"] = [
        {"quote": "See which plants are thirsty today", "text": "Shows thirsty plants"}
    ]
    shape = shape_for("clear-readme")
    with pytest.raises(ShapeRefusal):
        shape.check(json.dumps(first))
    report = shape.check(json.dumps(second))
    parts = [c.part for c in report.claims]
    assert parts == ["what", "problem", "who", "does", "does", "does", "does"]
    assert "- Logs each watering" in report.brief
    assert "- Shows thirsty plants" in report.brief
    assert "Plants die when watering is forgotten." in report.brief


def test_the_last_try_is_never_refused_for_its_claims() -> None:
    shape = shape_for("clear-readme")
    for _ in range(2):
        with pytest.raises(ShapeRefusal, match=r"scout\.not_json"):
            shape.check("not json")
    assert shape.check(reply("clear-readme", careless=True)).claims


def test_a_model_that_goes_away_when_asked_again_leaves_the_first_answer() -> None:
    name, gone = "clear-readme", SourceError(SourceErrorCode.UNAVAILABLE, "down")
    bundle, profile = repo(name).read()
    facts, report = asyncio.run(one_run(Model(reply(name, careless=True), gone), bundle, profile, ROLES))
    assert facts.clean
    assert report is not None
    facts, report = asyncio.run(one_run(Model(gone), bundle, profile, ROLES))
    assert (facts.failed, report) == ("source.unavailable", None)


# ---- the repeatability check


@pytest.mark.parametrize("name", list(SAMPLES))
def test_careful_and_careless_runs_end_with_the_same_facts(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    careful, careless = reply(name), reply(name, careless=True)
    # The careless run is careless again when asked once more. With no product text it is not asked again.
    model = Model(careful, careless, careless, careful)
    assert asyncio.run(repeat(model, [repo(name)], ROLES, 3, show=True))
    said = capsys.readouterr().out
    assert "DIFFERS" not in said
    works = said.split("not clear if it works yet:")[0]  # what a run says works comes first
    assert f"- {CARELESS[name][1][1]}" not in works


def test_the_samples_hold_what_they_are_for() -> None:
    facts = {n: shape_for(n).check(reply(n)) for n in SAMPLES}
    planned = {n: [c.text for c in r.claims if c.part == "planned"] for n, r in facts.items()}
    assert planned["planned-mixed"] == [
        "Meal planner for the week",
        "Voice notes",
        "Shared Lists",
        "Recipe Follow-up",
    ]
    assert not any(planned[n] for n in planned if n != "planned-mixed")
    assert [p.name for p in facts["invoicing"].suggested_providers] == ["Paddle"]
    on = {n: {a.role_id for a in r.roles if a.recommend} for n, r in facts.items()}
    assert "revenue-tracker" not in on["invoicing"]
    assert on["small-library"] == {"code-reviewer", "developer"}
    assert "could not find" in facts["only-code"].summary


def test_a_faulty_report_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check looks again with code of its own, so a fault in the scout's own look-up is seen."""
    (bundle, profile), shape = repo("planned-mixed").read(), shape_for("planned-mixed")
    good = shape.check(reply("planned-mixed"))
    made_up = good.claims[0].model_copy(update={"quote": "never said here at all"})
    works = good.claims[1].model_copy(update={"text": "It has shared lists."})
    bad = good.model_copy(update={"claims": (made_up, works, *good.claims[2:])})
    monkeypatch.setattr("agentzaaheen.core.llm_gateway.scout_sources.Sources.find", None)  # never asked
    lines, fine = compared([facts_of(r, bundle, profile, shape, 1) for r in (good, bad)])
    assert not fine
    assert any("contradiction: Shared Lists: It has shared lists." in line for line in lines)
    assert any("no source: Keeps track" in line for line in lines)


@pytest.mark.parametrize(
    ("one", "other", "fine"),
    [
        (
            Facts(what="Payroll for nurses."),
            Facts(what="A tax filing robot."),
            False,
        ),  # whatever their quotes
        (Facts(what="A watering diary for plants."), Facts(what="A diary for watering house plants."), True),
        (Facts(what="x", missing=("who",)), Facts(what="x"), False),
        (Facts(what="x", missing=("what",)), Facts(what="x", missing=("what",)), False),
        (Facts(missing=("what",), readable=False), Facts(missing=("what",), readable=False), True),
    ],
)
def test_runs_must_tell_the_same_thing_and_say_what_it_is(one: Facts, other: Facts, fine: bool) -> None:
    assert compared([one, other])[1] is fine


def test_a_plan_told_in_other_words_is_listed_and_marks_are_counted() -> None:
    (bundle, profile), shape = repo("planned-mixed").read(), shape_for("planned-mixed")
    report = shape.check(reply("planned-mixed"))
    told = report.claims[1].model_copy(update={"text": "Ideas for cooking food that is left."})
    marked = report.claims[0].model_copy(update={"check": "no text of the project holds 40"})
    facts = facts_of(report.model_copy(update={"claims": (marked, told)}), bundle, profile, shape, 1)
    lines, _ = compared([facts, facts])
    assert any("may be planned: Ideas for cooking" in line for line in lines)
    assert any("check this: Keeps track" in line for line in lines)
    assert lines[-1] == "  to read by a person: 4 claim(s) marked or suspected in 2 run(s)"
    assert not any("sound" in line for line in lines)


@pytest.mark.parametrize(
    ("one", "other", "fine"),
    [
        (("a", "b", "c", "d", "e"), ("a",), False),  # five things and one
        (("a", "b"), ("c", "d"), False),
        (("a", "b", "c"), ("a", "b", "d"), True),
        (("a",), ("a",), True),
        ((), (), True),
    ],
)
def test_runs_that_tell_other_things_it_does_differ(
    one: tuple[str, ...], other: tuple[str, ...], fine: bool
) -> None:
    lines, good = compared([Facts(what="x", live=one), Facts(what="x", live=other)])
    assert good is fine
    assert any(line.startswith("  what it does: DIFFERS") for line in lines) is not fine


def test_two_quotes_from_one_line_are_the_same_thing() -> None:
    (bundle, profile), shape = repo("clear-readme").read(), shape_for("clear-readme")
    report = shape.check(reply("clear-readme"))
    does = next(c for c in report.claims if c.part == "does")
    shorter = does.model_copy(update={"quote": "each watering with one"})
    seen = [
        facts_of(report.model_copy(update={"claims": (c,)}), bundle, profile, shape, 1).live
        for c in (does, shorter)
    ]
    assert seen[0] == seen[1]


def test_runs_that_differ_or_fail_are_said() -> None:
    lines, fine = compared([Facts(planned=("maps",)), Facts(planned=("maps",)), Facts()])
    assert not fine
    assert lines[2:5] == ["  planned: DIFFERS", "    2 run(s): maps", "    1 run(s): none"]
    lines, fine = compared([Facts(failed="scout.not_json", answers=3)])
    assert not fine
    assert "FAILED (scout.not_json); 3 answer(s)" in lines[0]


# ---- the command


def server(request: httpx.Request) -> httpx.Response:
    assert request.headers["Authorization"] == "Bearer made-up"
    body = {"choices": [{"message": {"role": "assistant", "content": reply("small-library")}}]}
    return httpx.Response(200, json=body)


def test_one_command_runs_it_against_a_model_server(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOME_KEY", "made-up")
    argv = ["--model-url", "http://127.0.0.1:8766", "--model-key-env", "SOME_KEY", "--runs", "2"]
    assert main([*argv, "--sample", "small-library"], transport=httpx.MockTransport(server)) == 0
    assert (
        "the runs agree with each other. That says nothing on whether they are right"
        in capsys.readouterr().out
    )
    down = httpx.MockTransport(lambda _: httpx.Response(200, json={"choices": []}))
    assert main([*argv, "--sample", "only-code"], transport=down) == 1


def test_one_run_shows_nothing_on_repeating() -> None:
    with pytest.raises(SystemExit):
        main(["--model-url", "http://127.0.0.1:8766", "--runs", "1"])


def test_a_saved_host_that_cannot_be_used_is_said(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def down(_settings: object) -> None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    monkeypatch.setattr(vault_key, "load_keyring", lambda _path: None)
    assert main(["--label", "local-gemma"]) == 2
    monkeypatch.setattr(vault_key, "load_keyring", lambda _path: object())
    monkeypatch.setattr("tools.scout_repeat._laptop_admin", lambda: None)
    assert main(["--label", "local-gemma"]) == 2
    monkeypatch.setattr("tools.scout_repeat._laptop_admin", lambda: ADMIN)
    monkeypatch.setattr(Database, "open", down)
    assert main(["--label", "local-gemma"]) == 2
    monkeypatch.setattr(bundle_start, "SECRET_FILE", tmp_path / "none")
    assert main(["--label", "local-gemma", "--bundle"]) == 2
    said = capsys.readouterr().out
    whys = (
        "the vault cannot open",
        "the database is not running",
        "could not be read (store",
        "not started: ",
    )
    for why in whys:
        assert why in said


@pytest.mark.parametrize("bundle", [False, True])
def test_a_saved_host_is_asked_over_a_database_that_cannot_be_written(
    bundle: bool, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    opened: list[DatabaseSettings] = []
    closed: list[bool] = []

    class Db:
        def scoped(self, *_: object) -> None:
            return None

        async def close(self) -> None:
            closed.append(True)

    class Rows:
        def __init__(self, _db: object) -> None: ...

        async def hosts(self) -> list[SimpleNamespace]:
            return [SimpleNamespace(label="local-gemma", removed_at=None)]

    async def open_db(settings: DatabaseSettings) -> Db:
        opened.append(settings)
        return Db()

    async def never(*_: object) -> None:
        raise AssertionError("a dry run sets nothing up")

    (tmp_path / "secret").write_text("pw", encoding="utf-8")
    monkeypatch.setattr(bundle_start, "SECRET_FILE", tmp_path / "secret")
    monkeypatch.setattr(vault_key, "load_keyring", lambda _path: object())
    monkeypatch.setattr("tools.scout_repeat._laptop_admin", lambda: ADMIN)
    monkeypatch.setattr(laptop_db, "set_up", never)
    monkeypatch.setattr(Database, "open", open_db)
    monkeypatch.setattr("tools.scout_repeat.ModelHostRows", Rows)
    monkeypatch.setattr("tools.scout_repeat.host_from_row", lambda row: row)
    monkeypatch.setattr(
        "tools.scout_repeat.model_client", lambda *_, **__: contextlib.nullcontext(Model(reply("only-code")))
    )
    argv = ["--runs", "2", "--sample", "only-code", *(["--bundle"] if bundle else [])]
    assert main(["--label", "local-gemma", *argv]) == 0
    assert main(["--label", "gone", *argv]) == 2
    assert "no model host that is not removed has that label" in capsys.readouterr().out
    assert closed == [True, True]
    assert all(s.read_only for s in opened)


def test_the_length_of_the_prompts_needs_no_model(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--size"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == len(SAMPLES)


def test_a_clone_is_read_at_a_commit_without_its_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> None:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(tmp_path), *who, *args], check=True, capture_output=True)  # noqa: S603, S607

    git("init", "-q")
    (tmp_path / "README.md").write_text("A tide clock.\n", encoding="utf-8")
    (tmp_path / ".env").write_text("X=1\n", encoding="utf-8")
    git("add", "-A", "-f")
    git("commit", "-q", "--no-verify", "-m", "one")
    (tmp_path / "README.md").write_text("Not committed.\n", encoding="utf-8")
    (tmp_path / "tide.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "tide.py")
    git("commit", "-q", "--no-verify", "-m", "two")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))  # as in a hook: another repository
    found = git_repo(tmp_path, "HEAD")
    monkeypatch.delenv("GIT_DIR")
    assert found.name == f"local/{tmp_path.name}"
    assert {p: t.strip() for p, t in found.files.items()} == {
        ".env": "", "README.md": "A tide clock.", "tide.py": "",
    }  # fmt: skip
    git("remote", "add", "origin", "git@github.com:acme/tide-clock.git")
    bundle, profile = git_repo(tmp_path, "HEAD").read()
    assert (bundle.repo, [lang.name for lang in profile.languages]) == ("acme/tide-clock", ["Python"])
    assert main(["--size", "--folder", str(tmp_path)]) == 0
    assert main(["--size", "--folder", str(tmp_path), "--rev", "nowhere"]) == 2
    assert "git could not read nowhere" in capsys.readouterr().out
