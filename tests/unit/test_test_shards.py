"""The parallel test run: no test file lost, no failure or missing coverage hidden."""

from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

import pytest

from tools import dev_db, run_owner, test_shards
from tools.run_owner import Owner
from tools.test_shards import Part

NOBODY = Owner(())  # a run that nobody above it can end


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(test_shards, "ROOT", tmp_path)
    (tmp_path / test_shards.OUTPUT).mkdir(parents=True)
    return tmp_path


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_every_file_is_in_exactly_one_part(root: Path) -> None:
    names = [f"tests/integration/test_{n}.py" for n in range(7)] + ["tests/unit/test_a.py", "tests/b_test.py"]
    for size, name in enumerate(names):
        _write(root, name, "#" * size)
    _write(root, "tests/gate_proofs/fixtures/test_bad.py", "")
    parts = test_shards.plan(test_shards.test_files(root), ["one", "two", "three"])
    assert sorted(file for part in parts for file in part.files) == sorted(names)
    assert [part.database_url for part in parts] == ["one", "two", "three", None, None]
    assert all("integration" not in file for part in parts[3:] for file in part.files)


def test_the_parts_measure_what_one_plain_run_measures() -> None:
    config = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text(encoding="utf-8"))
    plain = config["tool"]["pytest"]["ini_options"]["addopts"].split()
    measured = {word for word in plain if word.startswith("--cov") and not word.startswith("--cov-report")}
    assert measured <= set(test_shards._ADDOPTS.split("=", 1)[1].split())


def test_more_databases_than_files_leaves_no_empty_part() -> None:
    parts = test_shards.plan([("tests/integration/test_a.py", 1)], ["one", "two"])
    assert parts == [Part("database-1", ("tests/integration/test_a.py",), "one")]


def test_databases_only_while_there_is_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    codes = {"agentzaaheen-dev-db-2": dev_db.EXIT_OK, "agentzaaheen-dev-db-3": dev_db.EXIT_LOW_MEMORY}
    monkeypatch.setattr(dev_db, "admin_url", lambda name=dev_db.NAME, port=dev_db.PORT: f"{name}:{port}")
    monkeypatch.setattr(dev_db, "up", lambda name, port: codes[name])
    assert test_shards.start_databases(3) == [f"agentzaaheen-dev-db-2:{dev_db.PORT + 1}"]


def test_no_room_for_databases_falls_back_to_the_usual_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dev_db, "admin_url", lambda: "the usual one")
    monkeypatch.setattr(dev_db, "up", lambda name, port: dev_db.EXIT_LOW_MEMORY)
    assert test_shards.start_databases(3) == ["the usual one"]


def test_a_failing_part_fails_the_run_and_shows_why(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(test_shards, "AT_ONCE", 1)
    _write(root, "tests/full_speed.py", "")
    _write(root, "test_good.py", "def test_good() -> None:\n    pass\n")
    _write(root, "test_bad.py", "def test_bad() -> None:\n    raise ValueError('the reason')\n")
    good = Part("good", ("test_good.py",))
    parts = [good, Part("bad", ("test_bad.py",), "postgresql://unused")]
    assert test_shards.run_parts(parts, NOBODY) is False
    out = capsys.readouterr().out
    assert "good passed" in out
    assert "bad FAILED" in out
    assert "the reason" in out
    test_shards.keep_times(parts)
    assert set(test_shards.last_times()) == {"test_good.py", "test_bad.py"}


def test_a_part_still_running_is_stopped_when_the_run_is(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Stuck:
        killed = False

        def poll(self) -> int | None:
            raise KeyboardInterrupt

        def kill(self) -> None:
            self.killed = True

    stuck = Stuck()
    monkeypatch.setattr(test_shards, "start", lambda _part: stuck)
    with pytest.raises(KeyboardInterrupt):
        test_shards.run_parts([Part("stuck", ())], NOBODY)
    assert stuck.killed


def test_the_parts_stop_when_the_push_above_them_is_gone(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Running:
        killed = False

        def poll(self) -> int | None:
            return None

        def kill(self) -> None:
            self.killed = True

    class Leaving(Owner):
        looks = iter([False, True])

        def gone(self) -> bool:
            return next(self.looks)

    started: list[Running] = []

    def start(_part: Part) -> Running:
        started.append(Running())
        return started[-1]

    monkeypatch.setattr(test_shards, "start", start)
    assert test_shards.run_parts([Part("a", ()), Part("b", ())], Leaving(())) is False
    assert [part.killed for part in started] == [True, True]
    assert "the command that started them has ended" in capsys.readouterr().out


def test_files_are_shared_out_by_the_time_they_took() -> None:
    files = [("tests/a.py", 900), ("tests/b.py", 100), ("tests/c.py", 100), ("tests/new.py", 100)]
    weights = test_shards.weigh(files, {"tests/a.py": 1.0, "tests/b.py": 9.0, "tests/c.py": 1.0})
    assert weights == [("tests/a.py", 1.0), ("tests/b.py", 9.0), ("tests/c.py", 1.0), ("tests/new.py", 1.0)]
    assert test_shards.split(weights, 2) == [("tests/b.py",), ("tests/a.py", "tests/c.py", "tests/new.py")]
    assert test_shards.weigh(files, {}) == files  # nothing timed yet: by size
    skipped = test_shards.weigh(files, dict.fromkeys((name for name, _ in files), 0.0))
    assert [len(share) for share in test_shards.split(skipped, 2)] == [2, 2]


def test_a_file_without_a_new_time_keeps_its_old_one(root: Path) -> None:
    _write(root, str(test_shards.TIMES), '{"tests/a.py": 5, "tests/b.py": 6}')
    case = '<testcase file="tests\\a.py" time="{}" />'
    _write(root, str(test_shards.OUTPUT / "one.xml"), f"<x>{case.format(1.5)}{case.format(0.25)}</x>")
    _write(root, str(test_shards.OUTPUT / "cut.xml"), "<x><testcase")
    test_shards.keep_times(
        [Part("one", ("tests/a.py",)), Part("cut", ("tests/b.py",)), Part("gone", ("tests/c.py",))]
    )
    assert test_shards.last_times() == {"tests/a.py": 1.75, "tests/b.py": 6.0}


@pytest.mark.parametrize("kept", ["{", "[1]", '{"a": null}', '{"a": "x"}'])
def test_an_unreadable_record_of_times_is_no_record(root: Path, kept: str) -> None:
    _write(root, str(test_shards.TIMES), kept)
    assert test_shards.last_times() == {}


def test_a_closed_window_does_not_keep_the_other_databases(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def down(*, name: str) -> int:
        asked.append(name)
        raise OSError("nobody reads this any more")

    monkeypatch.setattr(dev_db, "down", down)
    test_shards.stop_databases(2)
    assert asked == ["agentzaaheen-dev-db-2", "agentzaaheen-dev-db-3"]


def test_missing_coverage_is_a_failure(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert test_shards.join_coverage([Part("gone", ())]) is False
    assert ".coverage.gone" in capsys.readouterr().out


@pytest.mark.parametrize(("codes", "expected"), [([0, 0], True), ([1], False)])
def test_coverage_is_joined_or_the_run_fails(
    root: Path, monkeypatch: pytest.MonkeyPatch, codes: list[int], expected: bool
) -> None:
    _write(root, str(test_shards.OUTPUT / ".coverage.a"), "")
    left = iter(codes)

    def fake(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(argv, next(left))

    monkeypatch.setattr("tools.test_shards.subprocess.run", fake)
    assert test_shards.join_coverage([Part("a", ())]) is expected


@pytest.mark.parametrize("tied", [True, False])
@pytest.mark.parametrize(("passed", "joined", "code"), [(True, True, 0), (False, True, 1), (True, False, 1)])
def test_main_drops_the_old_report_and_its_databases(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    passed: bool,
    joined: bool,
    code: int,
    tied: bool,
) -> None:
    _write(root, "coverage.json", "old")
    _write(root, "tests/unit/test_a.py", "")
    removed: list[str] = []

    def down(*, name: str) -> int:
        removed.append(name)
        return 0

    monkeypatch.setattr(test_shards, "start_databases", lambda _wanted: [None])
    monkeypatch.setattr(test_shards, "run_parts", lambda _parts, _owner: passed)
    monkeypatch.setattr(run_owner, "tie_children", lambda: tied)  # never this test run itself
    monkeypatch.setattr(test_shards, "join_coverage", lambda _parts: joined)
    monkeypatch.setattr(dev_db, "down", down)
    assert test_shards.main() == code
    assert not (root / "coverage.json").exists()
    assert ("could not tie" in capsys.readouterr().out) is not tied
    assert removed == [f"agentzaaheen-dev-db-{number}" for number in (2, 3, 4)]
