"""The project scorecard: does the same agent team do the same jobs equally well in several projects?

It reads what the app kept of every job the agents did in a time window, in each project named, and shows per
project and role: the jobs begun by themselves and by a person (apart), how they ended with the failure
codes, the tools that answered, the Board's verdict by round and what the Board cost; then each role side by
side, project by project: pass, fail, not tested, or cannot run here. What counts as a job and as a pass is
said in one place, :mod:`tools.project_scorecard_count`; what a cell may say in
:mod:`tools.project_scorecard_cells`.

**It cannot write.** It logs in as the dashboard does without setting anything up (no migration, no role),
and every transaction is read-only, so Postgres itself refuses a write. Each project is read behind its own
wall (row-level security), through a handle for that project alone.

It prints project addresses, role names, codes and counts: never a task, a finding, a title or a customer's
words. A tool a customer added is only "an added tool".

**Not every run is a job.** Monitoring is woken by the watch every 5 minutes, not by a task: those are counted
apart as "its own watch runs", never as tested or passed.

Known limits:
- a person's own task and a chain's earlier steps are never reviewed: they can show a failure, never a pass;
- a tool "answered" also when its answer was that the service is not connected;
- tools are known only for jobs that left a finding;
- only GitHub, Paddle, Supabase, a revenue service and a mailbox can be told missing, from the connections
  the project keeps: a key given another way looks missing, a shared account (uptime, scheduled jobs) and an
  added tool are not looked at;
- a schedule refused before a task was kept leaves only an audit entry, so it is not counted;
- how many steps a chain has is read as it is now, not as it was when it ran;
- the agents' job-card versions are not compared: two projects may run different ones.

Usage:
    python -m tools.project_scorecard --workspace SLUG [--workspace SLUG ...] [--since DAY] [--until DAY]
    python -m tools.project_scorecard --all [--json]
    add --bundle inside the bundle's app container (docker exec agentzaaheen-app-1 python -m tools...)

Days are UTC (2026-12-24, or 2026-12-24T21:00+04:00). A job counts in the window it began in: from --since
(default: 14 days before --until) up to, not including, --until (default: now).

Exit code: 0 when the scorecard was made, whatever it says; 1 when it could not be.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from pydantic import SecretStr

from agentzaaheen.core.registry.roles import tools_of
from agentzaaheen.core.store import (
    AgentRows,
    BoardFixes,
    ChainReviews,
    Connections,
    Database,
    DatabaseSettings,
    JobTasks,
    RoleVersionRows,
    Scoped,
    StoreError,
    WorkspaceRow,
    WorkspaceRows,
    check_schema,
)
from tools import bundle_start, dev_db, laptop_db
from tools.project_scorecard_cells import SMALL_SAMPLE, RoleCard, Side, cell_words, verdict_of
from tools.project_scorecard_count import PASSES, Result, jobs_of, lacks_all, missing_for

type Cards = dict[str, RoleCard]  # by role
Clock = Callable[[], datetime]

DEFAULT_DAYS = 14
UNKNOWN_ROLE = "unknown-role"
_HAS_KEY = frozenset({"live", "failing"})  # a failing service is connected: what it does is the agent's test
THE_RULE = (
    "A pass is a job that finished without failure and that the Board said is ready with no points, at the "
    "first try or after the agent's own fix, and that no person set aside. A job the Board rewrote itself is "
    "not a pass."
)
_RESULT_WORDS = {
    Result.FIRST_TRY: "ready first time",
    Result.AFTER_FIX: "ready after a fix",
    Result.BOARD_WROTE: "finished by the Board itself",
    Result.TO_PERSON: "not ready, left to a person",
    Result.FAILED: "failed",
    Result.NOT_JUDGED: "finished, not judged",
    Result.CANNOT_RUN: "a service is not connected",
    Result.NOT_STARTED: "refused before it began",
    Result.INTERRUPTED: "cut off by an app restart",
    Result.GOING: "still going",
}


class NoScorecardError(Exception):
    """The scorecard cannot be made; the message says why in plain words."""


# ---- reading


async def read_project(scope: Scoped, since: datetime, until: datetime) -> Cards:
    """One project's roles, read through its own handle."""
    agents = await AgentRows(scope).agents()
    connected = {c.connector for c in await Connections(scope).list_for_workspace() if c.status in _HAS_KEY}
    cards: Cards = {}
    for agent in agents:
        pack = await RoleVersionRows(scope).get(agent.role_id, agent.version)
        tools = tools_of("" if pack is None else pack.files.get("ROLE.md", ""))
        cards[agent.role_id] = RoleCard(
            here=True,
            switched_on=agent.enabled,
            missing=missing_for(tools, connected),
            lacks_all=lacks_all(tools, connected),
        )
    kept = JobTasks(scope)
    tasks = await kept.between(since, until)
    reviews = await ChainReviews(scope).rounds(list({t.piece for t in tasks}))
    fixes = await BoardFixes(scope).of([r.review_id for rounds in reviews.values() for r in rounds])
    roles = {a.agent_id: a.role_id for a in agents}
    for job in jobs_of(tasks, reviews, fixes):
        cards.setdefault(roles.get(job.agent_id, UNKNOWN_ROLE), RoleCard()).add(job)
    for name, outcomes in (await kept.without_task(since, until)).items():
        role = next((a.role_id for a in agents if str(a.agent_id) == name), None)
        if role is not None:  # a built-in job of the app (the scout) is not one of the project's agents
            cards[role].watch_runs = Counter(outcomes)
    return cards


def chosen(found: Sequence[WorkspaceRow], slugs: Sequence[str] | None) -> list[WorkspaceRow]:
    """The active projects at ``slugs`` in the order given (``None``: every one), or why not."""
    if slugs is None:
        if not found:
            raise NoScorecardError("there are no active projects")
        return list(found)
    by_slug = {w.slug: w for w in found}
    unknown = [slug for slug in slugs if slug not in by_slug]
    if unknown:
        raise NoScorecardError(f"there is no active project {', '.join(unknown)}")
    return [by_slug[slug] for slug in dict.fromkeys(slugs)]


async def read_all(
    url: SecretStr, tenant: UUID, slugs: Sequence[str] | None, since: datetime, until: datetime
) -> dict[str, Cards]:
    """Every project named, by its address, over connections that cannot write."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1, read_only=True))
    try:
        await check_schema(db)
        projects = chosen(await WorkspaceRows(db.scoped(tenant)).workspaces(), slugs)
        return {w.slug: await read_project(db.scoped(tenant, w.workspace_id), since, until) for w in projects}
    finally:
        await db.close()


# ---- showing


def side_by_side(projects: Mapping[str, Cards]) -> dict[str, Cards]:
    """Each role's card in every project named; a project without the role has an empty one."""
    roles = sorted({role for cards in projects.values() for role in cards})
    return {role: {slug: cards.get(role, RoleCard()) for slug, cards in projects.items()} for role in roles}


def dollars(micro: int) -> str:
    """Millionths of a US dollar as an amount."""
    return f"USD {micro // 1_000_000}.{micro % 1_000_000 // 100:04d}"


def _counted(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{name} x{n}" for name, n in sorted(counts.items(), key=lambda c: (-c[1], c[0])))


def _side_lines(began: str, side: Side) -> list[str]:
    if not side.jobs:
        return [f"    {began}: no jobs"]
    lines = [f"    {began}: {side.jobs} ({side.finished} finished, {side.failed} failed)"]
    lines.append(
        "      " + "; ".join(f"{_RESULT_WORDS[r]} {side.results[r]}" for r in Result if side.results[r])
    )
    for result, codes in side.codes.items():
        said = "failure codes" if result is Result.FAILED else f"{_RESULT_WORDS[result]}, because"
        lines.append(f"      {said}: {_counted(codes)}")
    return lines


def _role_lines(role: str, card: RoleCard) -> list[str]:
    lines = [f"  {role}: {cell_words(card)}"]
    lines += _side_lines("begun by themselves", card.by_itself)
    lines += _side_lines("begun by a person", card.by_person)
    rounds = sorted({round_no for round_no, _ in card.verdicts})
    for round_no in rounds:
        said = {code: n for (at, code), n in card.verdicts.items() if at == round_no}
        lines.append(f"    Board, round {round_no}: {_counted(said)}")
    if card.watch_runs:
        lines.append(f"    its own watch runs (no task, nobody judges them): {_counted(card.watch_runs)}")
    if card.retries:
        lines.append(
            f"    chain steps tried again: {card.retries} (passed only then: {card.passed_on_retry})"
        )
    if card.tools:
        lines.append(f"    tools that answered (jobs): {_counted(card.tools)}")
    if card.missing:
        lines.append(f"    not connected here: {', '.join(card.missing)}")
    if card.verdicts:
        lines.append(f"    Board cost: {dollars(card.board_cost_micro)}")
    return lines


def as_text(projects: Mapping[str, Cards], since: datetime, until: datetime) -> str:
    """The plain-English scorecard."""
    lines = [f"Jobs begun from {since:%Y-%m-%d %H:%M} up to {until:%Y-%m-%d %H:%M} UTC.", THE_RULE]
    for slug, cards in projects.items():
        cost = sum(c.board_cost_micro for c in cards.values())
        lines += ["", f"{slug} (Board cost: {dollars(cost)})"]
        lines += [line for role in sorted(cards) for line in _role_lines(role, cards[role])]
        lines += [] if cards else ["  no agents"]
    rows = [["role", *projects]]
    rows += [[role, *map(cell_words, cells.values())] for role, cells in side_by_side(projects).items()]
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines += ["", f"Side by side (passed/tested; under {SMALL_SAMPLE} tested is a small sample)"]
    lines += [
        "  " + " | ".join(word.ljust(w) for word, w in zip(row, widths, strict=True)).rstrip() for row in rows
    ]
    lines += ["", "Verdict per role"]
    lines += [f"  {role}: {verdict_of(cells)}" for role, cells in side_by_side(projects).items()]
    return "\n".join(lines)


def _side_json(side: Side) -> dict[str, object]:
    return {
        "jobs": side.jobs,
        "finished": side.finished,
        "failed": side.failed,
        "codes": {result.value: dict(codes) for result, codes in side.codes.items()},
        "results": {r.value: side.results[r] for r in Result},
    }


def _card_json(card: RoleCard) -> dict[str, object]:
    rounds: dict[str, dict[str, int]] = {}
    for (round_no, code), n in sorted(card.verdicts.items()):
        rounds.setdefault(str(round_no), {})[code] = n
    return {
        "cell": card.cell.value,
        "passed": card.passed,
        "tested": card.tested,
        "small_sample": 0 < card.tested < SMALL_SAMPLE,
        "has_agent": card.here,
        "switched_on": card.switched_on,
        "not_connected": list(card.missing),
        "by_themselves": _side_json(card.by_itself),
        "by_a_person": _side_json(card.by_person),
        "board_rounds": rounds,
        "not_judged": card.not_judged,
        "retries": card.retries,
        "passed_on_retry": card.passed_on_retry,
        "watch_runs": dict(card.watch_runs),
        "tools_answered": dict(sorted(card.tools.items())),
        "board_cost_micro_usd": card.board_cost_micro,
    }


def as_json(projects: Mapping[str, Cards], since: datetime, until: datetime) -> str:
    """The scorecard as JSON: the same facts as the text."""
    said = {
        "since": since.isoformat(),
        "until": until.isoformat(),
        "pass_means": THE_RULE,
        "pass_results": sorted(r.value for r in PASSES),
        "projects": list(projects),
        "roles": {
            role: {"verdict": verdict_of(cells), "projects": {s: _card_json(c) for s, c in cells.items()}}
            for role, cells in side_by_side(projects).items()
        },
    }
    return json.dumps(said, indent=1)


# ---- the command


def _moment(text: str) -> datetime:
    """A day or a time; one with no zone is UTC."""
    at = datetime.fromisoformat(text)
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _parser() -> argparse.ArgumentParser:
    words = __doc__ or ""
    parser = argparse.ArgumentParser(
        description=words.partition("\n")[0],
        epilog="Known limits:" + words.partition("Known limits:")[2].partition("Usage:")[0].rstrip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--workspace", action="append", metavar="SLUG", help="a project's address; repeat it")
    which.add_argument("--all", action="store_true", help="every active project")
    parser.add_argument("--since", type=_moment, help=f"from this day (default: {DEFAULT_DAYS} days back)")
    parser.add_argument("--until", type=_moment, help="up to, not including, this day (default: now)")
    parser.add_argument("--json", action="store_true", help="write JSON instead of the table")
    parser.add_argument(
        "--bundle", action="store_true", help="inside the bundle's app container (the server)"
    )
    return parser


def laptop_admin() -> str | None:
    """The laptop database's address, or ``None`` when it is not running."""
    return dev_db.admin_url(name=laptop_db.NAME, label_value=laptop_db.LABEL_VALUE, port=laptop_db.PORT)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def main(  # noqa: PLR0913  # the outside world (env, files, database, clock) is injectable for tests
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    admin: Callable[[], str | None] = laptop_admin,
    login: Callable[[str], SecretStr] = laptop_db.app_url,
    secret_file: Path = bundle_start.SECRET_FILE,
    tenant: UUID = laptop_db.LAPTOP_TENANT,
    clock: Clock = _utc_now,
) -> int:
    """Read the projects named and print their scorecard."""
    ns = _parser().parse_args(argv)
    until: datetime = ns.until or clock()
    since: datetime = ns.since or until - timedelta(days=DEFAULT_DAYS)
    if since >= until:
        return _stop("--since must be before --until")
    try:
        with contextlib.redirect_stdout(sys.stderr):  # stdout is the scorecard only
            if ns.bundle:
                env = os.environ if environ is None else environ
                address: str | None = bundle_start.admin_url(env, bundle_start.read_secret(secret_file))
            else:
                address = admin()
            if address is None:
                raise NoScorecardError("start the database first: python -m tools.laptop_db up")
            slugs = None if ns.all else ns.workspace
            projects = asyncio.run(read_all(login(address), tenant, slugs, since, until))
    except (NoScorecardError, bundle_start.NotReadyError) as exc:
        return _stop(str(exc))
    except StoreError as exc:
        return _stop(f"the database could not be read ({exc.code.value})")
    print((as_json if ns.json else as_text)(projects, since, until))
    return 0


def _stop(words: str) -> int:
    print(f"project-scorecard: {words}.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
