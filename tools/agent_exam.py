"""The agent exam: do our agents do their real jobs? Run it after every change to the runner or a role.

Each item is one real task given to one agent of a **demo project** (made by ``tools.demo_seed``; any other
project is refused), through the normal queue, runner and policy checks, then graded by code
(``tools.agent_exam_tasks``). Numbers, pull requests and team findings are made up. The exam switches
nothing on: give the demo project its agents, their switches and caps on the Agents tab first. What cannot
run is said with the reason and never counted as passed.

It uses the real model (several minutes a task on the server), the web search allowance and, for B1, one
small Claude call under the Board review's monthly cap.

Usage:
    python -m tools.agent_exam --workspace SLUG [--only R1,A2] [--json]
    python -m tools.agent_exam --workspace SLUG --dry-run          # what would run; nothing is written
    python -m tools.agent_exam --workspace SLUG --grade-only TASK_ID [TASK_ID ...]
    add --bundle inside the bundle's app container (docker exec agentzaaheen-app-1 python -m tools...)

Exit code: 0 when at least one item ran and none failed (a dry run: 0), 1 otherwise. The table or JSON is
written to stdout, everything else to stderr.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen.core.policy import Principal
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError, WorkspaceRow
from tools import bundle_start, config_folder, dashboard, laptop_db
from tools.agent_exam_run import Clock, Exam, ExamRefusedError, demo_project, exam_person, wire
from tools.agent_exam_tasks import ALL_IDS, ITEMS, REVIEW_ID, REVIEW_TASK, Result, Status, table, wanted_ids
from tools.dashboard_switches import LAPTOP_TENANT
from tools.demo_seed import Prepare, SetUp, utc_now
from tools.standby_file import FILE_NAME as STANDBY_FILE


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--workspace", required=True, help="the demo project's address")
    parser.add_argument("--only", help=f"only these items, like R1,A2 (all: {', '.join(ALL_IDS)})")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--dry-run", action="store_true", help="say what would run; run and write nothing")
    how.add_argument(
        "--grade-only", nargs="+", type=UUID, metavar="TASK_ID", help="grade exam tasks that already ended"
    )
    parser.add_argument("--json", action="store_true", help="write JSON instead of the table")
    parser.add_argument("--person", type=UUID, help="the owner's user id (default: the first owner)")
    parser.add_argument(
        "--bundle", action="store_true", help="inside the bundle's app container (the server)"
    )
    return parser


async def _found(url: SecretStr, slug: str, person: UUID | None) -> tuple[WorkspaceRow, Principal]:
    """The demo project and the person, or :class:`ExamRefusedError`."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
    try:
        return await demo_project(db, LAPTOP_TENANT, slug), await exam_person(db, LAPTOP_TENANT, person)
    finally:
        await db.close()


def _dashboard_options(bundle: bool, data: Path) -> argparse.Namespace:
    """The dashboard's own options: with the bundle's keys and settings folder, or the laptop's."""
    argv = config_folder.service_key_options()
    if bundle:
        keys = data / "keys"
        argv += ["--vault-key", str(keys / "vault.key"), "--names-key", str(keys / "names.key")]
        argv += bundle_start.config_options(data)
    return dashboard._parser().parse_args(argv)


def _as_json(slug: str, results: Sequence[Result], *, dry: bool) -> str:
    count = {s: sum(1 for r in results if r.status is s) for s in Status}
    said = {
        "workspace": slug,
        "dry_run": dry,
        "passed": count[Status.PASS],
        "failed": count[Status.FAIL],
        "not_run": count[Status.NOT_RUN],
        "items": [asdict(r) for r in results],
    }
    return json.dumps(said, indent=1)


def _tasks_shown(ids: Sequence[str]) -> list[str]:
    """Each item's exact task, for a dry run."""
    return [
        "",
        "The tasks:",
        *(f"  {i.id} ({i.role}): {i.task}" for i in ITEMS if i.id in ids),
        *([f"  {REVIEW_ID}: {REVIEW_TASK}"] if REVIEW_ID in ids else []),
    ]


def main(  # noqa: PLR0913  # the outside world (env, files, database, network, clock) is injectable for tests
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    prepare: Prepare = laptop_db.prepare,
    set_up: SetUp = laptop_db.set_up,
    clock: Clock = utc_now,
    transport: httpx.AsyncBaseTransport | None = None,
    secret_file: Path = bundle_start.SECRET_FILE,
    data: Path = bundle_start.DATA,
) -> int:
    """Run (or only grade, or only list) the exam and print how it went."""
    ns = _parser().parse_args(argv)
    ids = wanted_ids(ns.only) if ns.only is not None else ALL_IDS
    if isinstance(ids, str):
        return _stop(ids)
    env = os.environ if environ is None else environ

    async def connect() -> SecretStr | None:
        if not ns.bundle:
            return await prepare()
        return await set_up(bundle_start.admin_url(env, bundle_start.read_secret(secret_file)))

    try:
        with contextlib.redirect_stdout(sys.stderr):  # the parts say what they do; stdout is the result only
            if ns.bundle and (data / STANDBY_FILE).exists():
                raise bundle_start.NotReadyError("this copy is in standby, so nothing may run here")
            url = asyncio.run(connect())
            if url is None:
                raise bundle_start.NotReadyError("start the database first: python -m tools.laptop_db up")
            workspace, person = asyncio.run(_found(url, ns.workspace, ns.person))
            options = _dashboard_options(ns.bundle, data)
            # The bundle hands the dashboard no environment: its keys come from the vault.
            kit = wire(options, {} if ns.bundle else env, url, workspace, clock=clock, transport=transport)

            async def examine() -> list[Result]:
                exam = Exam(kit, workspace, person)
                try:
                    if ns.grade_only:
                        return await exam.regrade(ns.grade_only)
                    return await exam.run(ids, dry=ns.dry_run)
                finally:
                    await kit.asking.close()
                    await kit.switches.close()

            results = asyncio.run(examine())
    except ExamRefusedError as exc:
        return _stop(f"refused: {exc}. Nothing was changed")
    except bundle_start.NotReadyError as exc:
        return _stop(f"not started: {exc}")
    except StoreError as exc:
        return _stop(f"the database could not be used ({exc.code.value})")
    if ns.json:
        print(_as_json(ns.workspace, results, dry=ns.dry_run))
    else:
        print("\n".join([*table(results), *(_tasks_shown(ids) if ns.dry_run else [])]))
    if ns.dry_run:
        return 0
    ran = [r for r in results if r.status is not Status.NOT_RUN]
    return 0 if ran and all(r.status is Status.PASS for r in ran) else 1


def _stop(words: str) -> int:
    print(f"agent-exam: {words}.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
