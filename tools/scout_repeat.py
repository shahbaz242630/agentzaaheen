"""Runs the scout several times on the same repository and says what changed between the runs (owner only).

A small model writes other words each time; the facts must stay the same. Each
run makes the real call (the same messages, checks and second try as on the
dashboard: ``tools.dashboard_scout.ask_scout``) on one bundle read once. Then
the runs are compared by facts, not by wording:

- **must not differ**: services found and suggested, what is planned, the
  recommended roles, which parts of the brief were found;
- **must be alike**: what the product is, by its words (:data:`LEAST_ALIKE`), and
  what it does, by the lines it was read from (:data:`LEAST_COMMON`);
- **must be there**: what the product is, in every run;
- **must be none**: claims whose quote is nowhere and planned things said to
  work, in the report as it would be saved. They are looked for by other, simpler
  code than the scout's own, so a fault in that is seen here;
- **shown only**: the claims marked for a person.

**It proves that the runs agree, not that they are right.** Three runs can tell
the same wrong thing from the same line. It lists what looks like a planned thing
told in other words, and counts the claims marked for a person; whether a claim
follows from its quote only a person can say: read them with ``--show``.

**Nothing is saved**: no run, no report, no file. The model sees only the
repository's text, as in a real run.

Usage:
    uv run python -m tools.scout_repeat --size                                # how long the prompts are
    uv run python -m tools.scout_repeat --label local-gemma --runs 3 --show   # the made-up repositories
    uv run python -m tools.scout_repeat --label local-gemma --folder PATH --rev origin/main --show
    uv run python -m tools.scout_repeat --model-url http://127.0.0.1:8766 --model-key-env NAME

``--label`` is a saved model host, its key opened from the vault for the call
(in the bundle's app container add ``--bundle``). ``--folder`` is a git clone:
its files at ``--rev`` are read, never its working files, under the name and
with the languages a real run would give the model; no made-up repository is run
unless ``--sample`` names one. The database is only read, over a connection that
cannot write: nothing is set up or migrated. A run takes minutes on a CPU,
and other agents wait longer for the model meanwhile. The laptop's own small
model (``tools.local_model``) has too little room for the scout's prompt.
Exit code 1: something differed, held a fault that code sees, or failed.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import os
import re
import subprocess  # nosec B404  # git only, with fixed arguments
import sys
import time
from collections import Counter
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway import ChatModel
from agentzaaheen.core.llm_gateway.scout import RoleBrief, ScoutReport, scout_messages
from agentzaaheen.core.llm_gateway.scout_sources import product_files
from agentzaaheen.core.net import ModelClient
from agentzaaheen.core.policy.model_routes import host_from_row
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.runner import AgentFailedError, CheckedModel
from agentzaaheen.core.sdk import (
    RepoBundle,
    RepoFile,
    RepoProfile,
    SourceError,
    pick_code,
    pick_files,
    pick_manifests,
)
from agentzaaheen.core.sdk.code import REPO_PATTERN
from agentzaaheen.core.sdk.repo_files import MAX_FILE_BYTES, is_secret_path
from agentzaaheen.core.sdk.site_status import MARK
from agentzaaheen.core.store import Database, DatabaseSettings, ModelHostRows, StoreError
from agentzaaheen.core.vault import Keyring
from agentzaaheen.plugins.roles import STARTER_ROLES
from tools import bundle_start, chat_probe, dev_db, laptop_db, vault_key
from tools.dashboard_models import model_client
from tools.dashboard_scout import ScoutShape, ask_scout
from tools.model_check import VaultSlots
from tools.scout_samples import SAMPLES, Files, bundle_of, profile_of

TIMEOUT_S = 900.0  # one answer
AGREE_IS_NOT_RIGHT = "That says nothing on whether they are right: read each claim beside its quote (--show)."
MUST_MATCH = ("services", "suggested", "planned", "roles", "missing")
LEAST_COMMON = 0.3  # of the things two runs say it does, of the run that says more
LEAST_ALIKE = 0.15  # of the letter groups of two runs' "what it is"; other words for one thing share more
Work = Callable[[ChatModel], Coroutine[Any, Any, bool]]


@dataclass(frozen=True)
class Repo:
    """One repository to try: its name, its files and, when read from a clone, their sizes."""

    name: str
    files: Files
    sizes: Mapping[str, int] | None = None

    def read(self) -> tuple[RepoBundle, RepoProfile]:
        """What a real run would read of it."""
        return bundle_of(self.name, self.files), profile_of(self.name, self.files, self.sizes)


@dataclass(frozen=True)
class Facts:
    """One run's outcome as facts that can be compared."""

    services: tuple[str, ...] = ()
    suggested: tuple[str, ...] = ()
    planned: tuple[str, ...] = ()
    roles: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()  # parts of the brief with no claim
    what: str = ""
    live: tuple[str, ...] = ()  # the lines "what it does" was read from
    unsupported: tuple[str, ...] = ()
    contradictions: tuple[str, ...] = ()
    marked: tuple[str, ...] = ()  # claims a person should check, with why
    suspects: tuple[str, ...] = ()  # claims without a mark that share words with a planned line
    faults: tuple[tuple[str, int], ...] = ()  # of the first usable answer, by kind
    answers: int = 0
    readable: bool = True  # the repository has a text that could say what it is
    failed: str | None = None

    @property
    def clean(self) -> bool:
        """Whether the run says what the product is (if a text does), and nothing false that code sees."""
        silent = self.readable and "what" in self.missing
        return self.failed is None and not (silent or self.unsupported or self.contradictions)


# Tags, link targets and footnotes: a reader does not see them, so no quote holds them.
_NOT_WORDS = re.compile(r"<[^<>]{0,500}>|\]\([^()]{0,500}\)|\]\[[^\[\]]{0,100}\]|\[\^[^\[\]]{1,40}\]")


def _letters(text: str) -> str:
    """Only letters and digits: a comparison that shares no code with the scout's own."""
    return "".join(c for c in html.unescape(text).casefold() if c.isalnum())


def _alike(one: str, other: str) -> float:
    """How much two texts share, from 0 to 1, by groups of three letters: it works in any language."""
    groups = [{t[i : i + 3] for i in range(max(len(t) - 2, 1))} for t in map(_letters, (one, other))]
    return len(groups[0] & groups[1]) / max(len(groups[0] | groups[1]), 1)


def _line_of(quote: str, texts: Sequence[RepoFile]) -> str:
    """The line the quote stands in, so two quotes from one line count as one thing."""
    wanted = _letters(quote)
    lines = (_letters(line) for f in texts for line in f.text.splitlines())
    return next((line for line in lines if wanted in line), wanted)


def _stems(text: str) -> set[str]:
    """The longer words by their first letters: rough, but not the scout's own way of comparing."""
    return {w[:4] for w in re.findall(r"[^\W\d_]{4,}", text.casefold())}


def _suspects(report: ScoutReport, texts: Sequence[RepoFile]) -> tuple[str, ...]:
    """Claims without a mark that share two words with a line marked as planned, and with no other line."""
    lines = [line for f in texts for line in f.text.splitlines()]
    planned = [line for line in lines if line.startswith(MARK)]
    found: list[str] = []
    for claim in report.claims:
        if claim.part in {"planned", "unclear"} or claim.check:
            continue
        others = [n for n in lines if n not in planned and _letters(claim.quote) not in _letters(n)]
        rare = _stems(claim.text) - set().union(*map(_stems, others))
        found += [
            f'{claim.text} | planned: "{line[:120]}"' for line in planned if len(rare & _stems(line)) > 1
        ]
    return tuple(found)


def facts_of(
    report: ScoutReport, bundle: RepoBundle, profile: RepoProfile, shape: ScoutShape, answers: int
) -> Facts:
    """The report's facts, with its claims looked up and compared once more."""
    texts = product_files(bundle)
    shown = _letters(_NOT_WORDS.sub("", " ".join(f.text for f in texts)))
    others = [c for c in report.claims if c.part not in {"planned", "unclear"}]
    sure = [c.text for c in report.claims if c.part == "planned" and not c.check]
    names = {n: _letters(n) for n in sure if len(n.split()) > 1}
    said = [c.text for c in others if not c.check] + [r.reason for r in report.roles]
    return Facts(
        services=tuple(sorted(p.name for p in profile.providers)),
        suggested=tuple(sorted(p.name for p in report.suggested_providers)),
        planned=tuple(sorted(c.text.casefold() for c in report.claims if c.part == "planned")),
        roles=tuple(sorted(r.role_id for r in report.roles if r.recommend)),
        missing=tuple(p for p in ("what", "problem", "who", "does") if all(c.part != p for c in others)),
        what=report.summary,
        live=tuple(sorted({_line_of(c.quote, texts) for c in others if c.part == "does"})),
        unsupported=tuple(
            c.text
            for c in report.claims
            if c.part != "planned" and (_letters(c.quote) not in shown or not _letters(c.quote))
        ),
        contradictions=tuple(
            f"{n}: {text}" for text in said for n, key in names.items() if key in _letters(text)
        ),
        marked=tuple(f"{c.text} ({c.check})" for c in report.claims if c.check),
        suspects=_suspects(report, texts),
        faults=tuple(sorted(Counter(f.why for f in shape.read[0].faults).items())),
        answers=answers,
        readable=bool(texts),
    )


async def one_run(
    model: ChatModel, bundle: RepoBundle, profile: RepoProfile, roles: tuple[RoleBrief, ...]
) -> tuple[Facts, ScoutReport | None]:
    """One dry run; a failure is a result too."""
    shape = ScoutShape(bundle, profile, roles)
    door = CheckedModel(model, role="scout", run_id="dry-run")
    try:
        report = await ask_scout(door, bundle, profile, shape)
    except AgentFailedError as exc:
        return Facts(answers=door.attempts, failed=door.last_refusal or exc.code), None
    except SourceError as exc:
        return Facts(answers=door.attempts, failed=exc.code.value), None
    return facts_of(report, bundle, profile, shape, door.attempts), report


def compared(runs: Sequence[Facts]) -> tuple[list[str], bool]:
    """What to print of these runs, and whether they agree and hold no fault code sees."""
    lines: list[str] = []
    good = all(r.clean for r in runs)
    done = [r for r in runs if r.failed is None]
    for name in MUST_MATCH if done else ():
        seen = Counter(getattr(r, name) for r in done)
        if len(seen) == 1:
            lines.append(f"  {name}: the same every time: {', '.join(next(iter(seen))) or 'none'}")
            continue
        good = False
        lines.append(f"  {name}: DIFFERS")
        lines += [f"    {times} run(s): {', '.join(found) or 'none'}" for found, times in seen.most_common()]
    if done:
        lives = [set(r.live) for r in done]
        shared, every = set.intersection(*lives), set.union(*lives)
        pairs = [(a, b) for a, b in combinations(lives, 2) if a or b]
        common = min((len(a & b) / max(len(a), len(b)) for a, b in pairs), default=1.0)
        good = good and common >= LEAST_COMMON
        word = "alike" if common >= LEAST_COMMON else "DIFFERS"
        lines.append(f"  what it does: {word}; {len(shared)} thing(s) in every run, {len(every)} in all")
        least = min((_alike(a.what, b.what) for a, b in combinations(done, 2)), default=1.0)
        good = good and least >= LEAST_ALIKE
        lines.append(f"  what it is: {'alike' if least >= LEAST_ALIKE else 'DIFFERS'} ({least:.0%} at least)")
    for n, run in enumerate(runs, start=1):
        end = f"FAILED ({run.failed})" if run.failed else "no fault that code sees" if run.clean else "FAULTY"
        faults = ", ".join(f"{count} {why}" for why, count in run.faults) or "none"
        lines.append(
            f"  run {n}: {end}; {run.answers} answer(s); faults in the first: {faults};"
            f" no source found for: {', '.join(run.missing) or 'nothing'}"
        )
        lines += [f"    no source: {text}" for text in run.unsupported]
        lines += [f"    contradiction: {text}" for text in run.contradictions]
        lines += [f"    check this: {text}" for text in run.marked]
        lines += [f"    may be planned: {text}" for text in run.suspects]
    to_read = sum(len(r.marked) + len(r.suspects) for r in runs)
    lines.append(f"  to read by a person: {to_read} claim(s) marked or suspected in {len(runs)} run(s)")
    return lines, good


def shown(report: ScoutReport) -> list[str]:
    """The brief, and under it each claim beside its quote, for a person to judge."""
    lines = [f"    | {line}" for line in report.brief.splitlines()]
    lines += [f"    | planned: {thing}" for thing in report.planned]
    lines += [f"    | not clear if it works yet: {thing}" for thing in report.unclear]
    lines += [
        f'    {c.part}: {c.text}\n      from {c.file}: "{c.quote}"{f" CHECK: {c.check}" if c.check else ""}'
        for c in report.claims
    ]
    lines += [f"    {r.role_id} ({'yes' if r.recommend else 'no'}): {r.reason}" for r in report.roles]
    return [*lines, *(f"    note: {n}" for n in report.notes)]


async def repeat(
    model: ChatModel, repos: Sequence[Repo], roles: tuple[RoleBrief, ...], runs: int, *, show: bool
) -> bool:
    """Every repository ``runs`` times, one answer at a time; whether all runs agree and hold no fault."""
    fine = True
    for repo in repos:
        bundle, profile = repo.read()
        found: list[Facts] = []
        print(f"{repo.name}: {len(repo.files)} files", flush=True)
        for n in range(1, runs + 1):
            started = time.monotonic()
            facts, report = await one_run(model, bundle, profile, roles)
            found.append(facts)
            print(f"  run {n} took {time.monotonic() - started:.0f} s", flush=True)
            if show and report is not None:
                print("\n".join(shown(report)), flush=True)
        lines, good = compared(found)
        print("\n".join(lines), flush=True)
        fine = fine and good
    return fine


def git_repo(folder: Path, rev: str) -> Repo:
    """A clone at ``rev``: every path, and the text of the files the scout or its profile reads.

    Raises ``ValueError`` if git cannot read it. Secret files are listed by name only, never read.
    """

    def git(*args: str) -> bytes:
        command = ["git", "-C", str(folder), *args]
        # Inside a git hook, git's own variables name the hook's repository and win over -C.
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        done = subprocess.run(command, capture_output=True, check=False, env=env)  # noqa: S603  # nosec B603
        if done.returncode:
            raise ValueError(f"git could not read {rev} in {folder}")
        return done.stdout

    commit = git("rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}").decode().strip()
    sizes: dict[str, int] = {}
    for entry in git("ls-tree", "-r", "-l", "-z", commit).decode("utf-8", "replace").split("\0"):
        about, _, path = entry.partition("\t")
        size = about.split()[-1] if about else "-"
        if size.isdigit():  # a submodule has none
            sizes[path] = int(size)
    readable = [p for p, size in sizes.items() if size <= MAX_FILE_BYTES and not is_secret_path(p)]
    files = dict.fromkeys(sizes, "")
    for path in {*pick_files(readable), *pick_manifests(readable), *pick_code(readable)}:
        files[path] = git("show", f"{commit}:{path}").decode("utf-8", "replace")
    try:
        origin = git("remote", "get-url", "origin").decode().strip().removesuffix(".git")
    except ValueError:
        origin = ""  # a clone of nothing: the folder's name does
    name = "/".join(re.split(r"[/:]", origin)[-2:])
    if not re.fullmatch(REPO_PATTERN, name):
        name = f"local/{re.sub(r'[^A-Za-z0-9_.-]+', '-', folder.resolve().name)}"
    return Repo(name, files, sizes)


def starter_roles() -> tuple[RoleBrief, ...]:
    """The role library as the scout is told it."""
    return tuple(RoleBrief(p.id, p.title, p.mission) for p in load_roles(STARTER_ROLES).offered)


def sizes(repos: Sequence[Repo], roles: tuple[RoleBrief, ...]) -> list[str]:
    """How long each repository's prompt is."""
    lines = []
    for repo in repos:
        messages = scout_messages(*repo.read(), roles)
        chars = sum(len(m["content"]) for m in messages)
        lines.append(f"{repo.name}: {chars} characters, about {chars // 4} tokens")
    return lines


async def through_host(
    url: SecretStr, keyring: Keyring, label: str, work: Work, transport: httpx.AsyncBaseTransport | None
) -> bool | None:
    """``work`` with the saved model host called ``label``; ``None`` if there is no such host."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=2, read_only=True))
    try:
        rows = await ModelHostRows(db.scoped(laptop_db.LAPTOP_TENANT)).hosts()
        row = next((r for r in rows if r.removed_at is None and r.label == label), None)
        if row is None:
            return None
        slots = VaultSlots(db, keyring)
        async with model_client(
            host_from_row(row), slots, timeout_s=TIMEOUT_S, transport=transport
        ) as client:
            return await work(client)
    finally:
        await db.close()


async def _through_url(
    url: str, name: str, key: SecretStr | None, work: Work, transport: httpx.AsyncBaseTransport | None
) -> bool:
    async with ModelClient(url, model=name, api_key=key, timeout_s=TIMEOUT_S, transport=transport) as client:
        return await work(client)


def _laptop_admin() -> str | None:
    return dev_db.admin_url(name=laptop_db.NAME, label_value=laptop_db.LABEL_VALUE, port=laptop_db.PORT)


def _saved_host(ns: argparse.Namespace, work: Work, transport: httpx.AsyncBaseTransport | None) -> bool | str:
    """The runs through a saved host, or why they could not start. The database is not set up, only read."""
    keyring = vault_key.load_keyring(chat_probe.BUNDLE_VAULT_KEY if ns.bundle else vault_key.KEY_FILE)
    if keyring is None:
        return "the vault cannot open the host's key"
    try:
        if ns.bundle:
            secret = bundle_start.read_secret(bundle_start.SECRET_FILE)
            admin: str | None = bundle_start.admin_url(os.environ, secret)
        else:
            admin = _laptop_admin()
        if admin is None:
            return "the database is not running"
        fine = asyncio.run(through_host(laptop_db.app_url(admin), keyring, ns.label, work, transport))
    except bundle_start.NotReadyError as exc:
        return f"not started: {exc}"
    except StoreError as exc:
        return f"the database could not be read ({exc.code.value})"
    return "no model host that is not removed has that label" if fine is None else fine


def _options(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--label", help="a saved model host's label, such as local-gemma")
    which.add_argument("--model-url", help="a model server's address")
    which.add_argument("--size", action="store_true", help="only say how long the prompts are")
    parser.add_argument("--model", default="local-gemma", help="with --model-url: the model's name there")
    parser.add_argument("--model-key-env", help="with --model-url: the variable that holds the server's key")
    parser.add_argument("--bundle", action="store_true", help="with --label: inside the app container")
    parser.add_argument("--runs", type=int, default=3, choices=range(2, 11), help="runs of each repository")
    parser.add_argument("--sample", action="append", choices=sorted(SAMPLES), help="only these made-up ones")
    parser.add_argument("--folder", type=Path, help="a git clone to read instead")
    parser.add_argument("--rev", default="HEAD", help="with --folder: the commit or branch to read")
    parser.add_argument("--show", action="store_true", help="print each brief with its quotes")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None, *, transport: httpx.AsyncBaseTransport | None = None) -> int:
    """Run and compare; 0 when every run agrees and holds no fault that code sees."""
    ns = _options(argv)
    names = ns.sample or ([] if ns.folder else list(SAMPLES))
    repos = [Repo(f"sample/{n}", SAMPLES[n]) for n in names]
    if ns.folder is not None:
        try:
            repos.append(git_repo(ns.folder, ns.rev))
        except ValueError as exc:
            print(f"scout-repeat: {exc}.")
            return 2
    roles = starter_roles()
    if ns.size:
        print("\n".join(sizes(repos, roles)))
        return 0

    async def work(model: ChatModel) -> bool:
        return await repeat(model, repos, roles, ns.runs, show=ns.show)

    if ns.label is not None:
        ended = _saved_host(ns, work, transport)
    else:
        key = os.environ.get(ns.model_key_env, "") if ns.model_key_env else ""
        secret = SecretStr(key) if key else None
        ended = asyncio.run(_through_url(ns.model_url, ns.model, secret, work, transport))
    if isinstance(ended, str):
        print(f"scout-repeat: {ended}.")
        return 2
    said = "the runs agree with each other" if ended else "the runs differ or hold faults: see above"
    print(f"scout-repeat: {said}. {AGREE_IS_NOT_RIGHT}")
    return 0 if ended else 1


if __name__ == "__main__":
    sys.exit(main())
