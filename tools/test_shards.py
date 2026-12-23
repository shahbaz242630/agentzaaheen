"""Run the whole test suite in parallel parts. Same tests and same coverage report, less waiting.

    uv run python -m tools.test_shards

Part 1 is every test that needs no database. The database tests are split over up to ``DB_PARTS`` parts, and
each has a throwaway Postgres of its own: their set-up drops server-wide roles, so two parts can never share
one. When Docker is short of memory there are fewer database parts, never fewer tests. Each part's output is
kept in ``.pytest_cache/shards/``; the coverage of all parts is joined into ``coverage.json``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tools import dev_db

ROOT = Path(__file__).resolve().parent.parent
DB_PARTS = 3
OUTPUT = Path(".pytest_cache") / "shards"
_SKIP = ("tests/gate_proofs/fixtures/",)
_TAIL_LINES = 60
# As in pyproject.toml, without the reports: those are written once, from all parts together.
_ADDOPTS = "addopts=-q --strict-markers --cov=agentzaaheen --cov=tools --cov-branch --cov-report="


@dataclass(frozen=True)
class Part:
    """One pytest run: its files, and the database it uses (None: whatever the tests find themselves)."""

    name: str
    files: tuple[str, ...]
    database_url: str | None = None


def test_files(root: Path) -> list[tuple[str, int]]:
    """Every test file pytest would find, with its size."""
    found = {*(root / "tests").rglob("test_*.py"), *(root / "tests").rglob("*_test.py")}
    names = [(path.relative_to(root).as_posix(), path.stat().st_size) for path in found]
    return sorted(item for item in names if not item[0].startswith(_SKIP))


def split(files: Sequence[tuple[str, int]], parts: int) -> list[tuple[str, ...]]:
    """Share files out so every part has about the same amount of test code. No file is lost or repeated."""
    shares: list[list[str]] = [[] for _ in range(parts)]
    sizes = [0] * parts
    for name, size in sorted(files, key=lambda item: (-item[1], item[0])):
        smallest = sizes.index(min(sizes))
        shares[smallest].append(name)
        sizes[smallest] += size
    return [tuple(sorted(share)) for share in shares if share]


def plan(files: Sequence[tuple[str, int]], databases: Sequence[str | None]) -> list[Part]:
    """One part without a database, then one part per database."""
    with_db = [item for item in files if item[0].startswith("tests/integration/")]
    without = tuple(name for name, _ in files if not name.startswith("tests/integration/"))
    parts = [Part("no-database", without)] if without else []
    shares = split(with_db, len(databases))
    return parts + [
        Part(f"database-{number}", share, url)
        for number, (share, url) in enumerate(zip(shares, databases, strict=False), start=1)
    ]


def start_databases(wanted: int) -> list[str | None]:
    """The usual dev database, plus extra ones while there is memory. Without the usual one: no extras."""
    urls: list[str | None] = [dev_db.admin_url()]
    if urls[0] is None:
        return urls
    for number in range(2, wanted + 1):
        name, port = dev_db.side_by_side(number)
        if dev_db.up(name=name, port=port) != dev_db.EXIT_OK:
            break
        urls.append(dev_db.admin_url(name=name, port=port))
    return urls


def stop_extra_databases(wanted: int) -> None:
    """Remove the extra databases this tool may have started; the usual one stays."""
    for number in range(2, wanted + 1):
        dev_db.down(name=dev_db.side_by_side(number)[0])


def start(part: Part) -> subprocess.Popen[bytes]:
    """Start one part; its output goes to its own file."""
    env = {**os.environ, "COVERAGE_FILE": str(ROOT / OUTPUT / f".coverage.{part.name}")}
    if part.database_url is not None:
        env["AGENTZAAHEEN_TEST_DATABASE_URL"] = part.database_url
    argv = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--durations=15", "-o", _ADDOPTS]
    with (ROOT / OUTPUT / f"{part.name}.log").open("wb") as log:
        return subprocess.Popen(  # noqa: S603
            [*argv, *part.files], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT
        )


def run_parts(parts: Sequence[Part]) -> bool:
    """Run every part at the same time and say how each one ended. True when all passed."""
    began = time.monotonic()
    running = {part.name: start(part) for part in parts}
    passed = True
    try:
        while running:
            for name, process in list(running.items()):
                code = process.poll()
                if code is None:
                    continue
                del running[name]
                passed = passed and code == 0
                minutes = (time.monotonic() - began) / 60
                print(
                    f"tests: {name} {'passed' if code == 0 else 'FAILED'} after {minutes:.1f} min", flush=True
                )
                lines = (ROOT / OUTPUT / f"{name}.log").read_text("utf-8", "replace").splitlines()
                print("\n".join(lines[-1:] if code == 0 else lines[-_TAIL_LINES:]), flush=True)
            time.sleep(0.5)
    finally:
        for process in running.values():
            process.kill()
    return passed


def join_coverage(parts: Sequence[Part]) -> bool:
    """Join every part's coverage into ``coverage.json``. False when any of it is missing."""
    files = [ROOT / OUTPUT / f".coverage.{part.name}" for part in parts]
    if missing := [file.name for file in files if not file.is_file()]:
        print(f"tests: no coverage from {', '.join(missing)}")
        return False
    data = f"--data-file={ROOT / OUTPUT / '.coverage'}"
    coverage = [sys.executable, "-m", "coverage"]
    for step in (["combine", data, *map(str, files)], ["json", "-q", data, "-o", "coverage.json"]):
        if subprocess.run([*coverage, *step], cwd=ROOT, check=False).returncode != 0:  # noqa: S603
            return False
    return True


def main() -> int:
    """Run the suite; 0 only when every part passed and all coverage was joined."""
    out = ROOT / OUTPUT
    out.mkdir(parents=True, exist_ok=True)
    # An old report must never stand in for this run.
    for old in (ROOT / "coverage.json", *out.glob(".coverage*")):
        old.unlink(missing_ok=True)
    try:
        parts = plan(test_files(ROOT), start_databases(DB_PARTS))
        for part in parts:
            print(f"tests: {part.name}: {len(part.files)} files", flush=True)
        passed = run_parts(parts)
    finally:
        stop_extra_databases(DB_PARTS)
    return 0 if passed and join_coverage(parts) else 1


if __name__ == "__main__":
    sys.exit(main())
