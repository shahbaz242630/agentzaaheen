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
from pydantic import SecretStr

from agentzaaheen.core.runner import ShapeRefusal
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import Database
from tools import bundle_start, chat_probe, vault_key
from tools.dashboard_scout import FAULTY_CLAIMS, ScoutShape
from tools.scout_repeat import Facts, compared, facts_of, git_files, main, one_run, repeat, starter_roles
from tools.scout_samples import SAMPLES, bundle_of, profile_of

ROLES = starter_roles()
Claim = tuple[str, str]

# What a careful model could answer for each made-up repository: (quote, text) by part.
CAREFUL: dict[str, dict[str, list[Claim]]] = {
    "clear-readme": {
        "what": [("Potting Bench is a watering diary", "A watering diary for house plants.")],
        "problem": [("Plants die because nobody remembers", "Plants die when watering is forgotten.")],
        "who": [("It is for plant collectors in small flats", "Plant collectors in small flats.")],
        "does": [("Log each watering with one tap", "Logs each watering")],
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
    "invoicing": ("does", ("Built on: Next.js, Supabase Auth, Paddle", "Takes money through Paddle")),
    "small-library": ("does", ("works on Python 3.12 and later", "Handles 9000 numbers")),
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


def shape_for(name: str) -> ScoutShape:
    return ScoutShape(bundle_of(name, SAMPLES[name]), profile_of(name, SAMPLES[name]), ROLES)


# ---- the second try


def test_faulty_claims_go_back_once_and_what_is_still_wrong_is_left_out() -> None:
    shape = shape_for("planned-mixed")
    with pytest.raises(ShapeRefusal) as refused:
        shape.check(reply("planned-mixed", careless=True))
    assert refused.value.code == FAULTY_CLAIMS
    assert "brief.what, item 2" in refused.value.tell
    assert "Shared Lists" in refused.value.tell
    report = shape.check(reply("planned-mixed", careless=True))
    assert report.summary == "Keeps track of the food in a kitchen."


def test_a_second_answer_that_is_unusable_or_poorer_never_costs_the_first() -> None:
    for second in ("not json", json.dumps({"brief": {}, "roles": []})):
        shape = shape_for("clear-readme")
        with pytest.raises(ShapeRefusal):
            shape.check(reply("clear-readme", careless=True))
        assert shape.check(second).summary == "A watering diary for house plants."


def test_the_last_try_is_never_refused_for_its_claims() -> None:
    shape = shape_for("clear-readme")
    for _ in range(2):
        with pytest.raises(ShapeRefusal, match=r"scout\.not_json"):
            shape.check("not json")
    assert shape.check(reply("clear-readme", careless=True)).claims


def test_a_model_that_goes_away_when_asked_again_leaves_the_first_answer() -> None:
    name, gone = "clear-readme", SourceError(SourceErrorCode.UNAVAILABLE, "down")
    bundle, profile = bundle_of(name, SAMPLES[name]), profile_of(name, SAMPLES[name])
    facts, report = asyncio.run(one_run(Model(reply(name, careless=True), gone), bundle, profile, ROLES))
    assert facts.sound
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
    assert asyncio.run(repeat(model, {name: SAMPLES[name]}, ROLES, 3, show=True))
    said = capsys.readouterr().out
    assert "DIFFERS" not in said
    assert CARELESS[name][1][1] not in said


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


def test_a_report_that_is_not_sound_is_said(capsys: pytest.CaptureFixture[str]) -> None:
    """The check looks again by itself: it does not trust that the report was cleaned."""
    name = "planned-mixed"
    bundle, profile, shape = bundle_of(name, SAMPLES[name]), profile_of(name, SAMPLES[name]), shape_for(name)
    good = shape.check(reply(name))
    made_up = good.claims[0].model_copy(update={"quote": "never said here at all"})
    bad = good.model_copy(update={"summary": "It has shared lists.", "claims": (made_up, *good.claims[1:])})
    facts = facts_of(bad, bundle, profile, shape, 1)
    assert not facts.sound
    lines, fine = compared([facts_of(good, bundle, profile, shape, 1), facts])
    assert not fine
    assert any("contradiction: Shared Lists: It has shared lists." in line for line in lines)
    assert any("no source: Keeps track" in line for line in lines)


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
    assert "every run agrees and is sound" in capsys.readouterr().out
    down = httpx.MockTransport(lambda _: httpx.Response(200, json={"choices": []}))
    assert main([*argv, "--sample", "only-code"], transport=down) == 1


def test_a_saved_host_that_cannot_be_used_is_said(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_database(*_: object) -> None:
        return None

    async def not_ready(*_: object) -> None:
        raise bundle_start.NotReadyError("no secret")

    monkeypatch.setattr(vault_key, "load_keyring", lambda _path: None)
    assert main(["--label", "local-gemma"]) == 2
    monkeypatch.setattr(vault_key, "load_keyring", lambda _path: object())
    monkeypatch.setattr(chat_probe, "database_url", no_database)
    assert main(["--label", "local-gemma"]) == 2
    monkeypatch.setattr(chat_probe, "database_url", not_ready)
    assert main(["--label", "local-gemma", "--bundle"]) == 2
    said = capsys.readouterr().out
    for why in ("the vault cannot open", "the database is not running", "not started: no secret"):
        assert why in said


def test_a_saved_host_is_asked_and_the_database_closed(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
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

    async def opened(_settings: object) -> Db:
        return Db()

    async def url(*_: object) -> SecretStr:
        return SecretStr("postgresql://pretend@127.0.0.1:1/none")

    monkeypatch.setattr(vault_key, "load_keyring", lambda _path: object())
    monkeypatch.setattr(chat_probe, "database_url", url)
    monkeypatch.setattr(Database, "open", opened)
    monkeypatch.setattr("tools.scout_repeat.ModelHostRows", Rows)
    monkeypatch.setattr("tools.scout_repeat.host_from_row", lambda row: row)
    monkeypatch.setattr(
        "tools.scout_repeat.model_client", lambda *_, **__: contextlib.nullcontext(Model(reply("only-code")))
    )
    argv = ["--runs", "1", "--sample", "only-code"]
    assert main(["--label", "local-gemma", *argv]) == 0
    assert main(["--label", "gone", *argv]) == 2
    assert "no model host that is not removed has that label" in capsys.readouterr().out
    assert closed == [True, True]


def test_the_length_of_the_prompts_needs_no_model(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--size"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == len(SAMPLES)


def test_a_clone_is_read_at_a_commit_without_its_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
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
    files = git_files(tmp_path, "HEAD")
    assert {p: t.strip() for p, t in files.items()} == {".env": "", "README.md": "A tide clock."}
    assert main(["--size", "--folder", str(tmp_path)]) == 0
    assert main(["--size", "--folder", str(tmp_path), "--rev", "nowhere"]) == 2
    assert "git could not read nowhere" in capsys.readouterr().out
