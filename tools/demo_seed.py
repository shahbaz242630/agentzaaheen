"""A made-up demo project for the championship video: a fake company's inbox that teaches one lesson.

``--workspace SLUG --company "NAME"`` makes a new project at that address (or reuses one this tool made)
and plays a few days of made-up email through the real code, oldest first:

- each email is kept as the mailbox reader keeps it, then sorted by the **real triage rules**
  (``core.runner.email_triage``, rules only: no model, no phone alert): newsletters with a List-Id go to
  L0, the customer questions and a supplier's delivery note wait for a person (L3), and an email asking
  to pay an invoice to new bank details is **L4** (severe) and stays L4 (it is never marked);
- the person marks a supplier's weekly offers **Not important** through the Email tab's own desk
  (``core.api.email_needs_you``), one click each, on separate days;
- then the project's lessons round runs once (``core.policy.lessons``): it proposes one lesson, which waits
  in Proposals for the owner's yes or no.

Every sender is on example.com, example.org or example.net; there are no names, amounts or addresses.

**It never touches a real project.** A project is this tool's only when its ``workspaces.add`` audit entry
says ``demo_seed: true`` (the audit log is append-only and chained, so that mark cannot be added later). Any
other project, and an address used before (addresses are never reused), is refused.

``--remove`` archives and erases the demo project through the normal rules (``core.policy.workspaces``),
as the person running it. The database asks for a passkey step-up on both; the terminal has none, so the
time of the run stands in for it and a ``demo_seed.removed`` entry says so (``via: terminal``,
``passkey: false``). Whoever can run this with the database's credentials already holds the database.

The person is the tenant's first owner, or ``--person USER_ID`` (an owner). Every step is audited like the
real one and logged in plain words. If the dashboard is running, restart it to see a new project.

Usage:
    python -m tools.demo_seed --workspace SLUG --company "Made-up Co" [--days 5] [--person USER_ID]
    python -m tools.demo_seed --workspace SLUG --remove [--person USER_ID]
    add --from-credentials to either on the server (systemd-run with the service's credentials)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.api.email_needs_you import EmailNeedsYouDesk
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Channel, Ledger, Principal, Role
from agentzaaheen.core.policy.lessons import LessonDesk
from agentzaaheen.core.policy.principal import owner_of, principal_of
from agentzaaheen.core.policy.workspaces import MAX_NAME, LifecycleVerdict, WorkspaceControl, slug_of
from agentzaaheen.core.runner.email_triage import StoreTriage, TriageJob
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.email import MailMessage
from agentzaaheen.core.store import (
    AuditRows,
    Database,
    DatabaseSettings,
    StoreError,
    WorkspaceRow,
    WorkspaceRows,
)
from agentzaaheen.core.store.connections import ConnectionRow
from agentzaaheen.core.store.db import Scoped
from agentzaaheen.core.store.email import EmailMessages
from agentzaaheen.core.store.email_marks import EmailMark
from agentzaaheen.core.store.email_triage import EmailTriageRows
from tools import laptop_db, server_core

Clock = Callable[[], datetime]
Prepare = Callable[[], Awaitable[SecretStr | None]]
SetUp = Callable[[str], Awaitable[SecretStr]]

TOOL = "system:demo-seed"
CONNECTOR = "gmail"
ADDED = "workspaces.add"  # the normal path's action: its details say demo_seed
MIN_DAYS, MAX_DAYS = 2, 7  # marks on two days at least; the Needs you list shows the last 7 days
LIST = "<weekly.trade-news.example.net>"  # the trade newsletter's List-Id
OFFERS = 4  # the supplier's weekly offers, each marked Not important in its own click


class Refused(Exception):  # noqa: N818  # a refusal, said to the person; not a failure of the tool
    """The tool will not touch this project (or cannot act for this person). ``code`` says why."""

    def __init__(self, code: str, words: str) -> None:
        super().__init__(words)
        self.code = code


@dataclass(frozen=True)
class Seeded:
    """What one seed run did."""

    workspace: WorkspaceRow
    created: bool
    emails: int  # new emails kept this run
    clicks: int  # Not important clicks that marked an email
    proposed: int  # lessons the round proposed


@dataclass(frozen=True)
class Planned:
    """One made-up email, when it arrives, and when the person marks it Not important (if they do)."""

    message: MailMessage
    marked_at: datetime | None = None


def utc_now() -> datetime:
    """The time now, in UTC."""
    return datetime.now(UTC)


def _mail(key: str, at: datetime, sender: str, subject: str, body: str, **more: Any) -> MailMessage:  # noqa: ANN401
    return MailMessage(
        message_id=f"demo-{key}", thread_id=f"demo-{key}", received_at=at, sender=sender, subject=subject,
        body=body, spf="pass", dkim="pass", dmarc="pass", **more,
    )  # fmt: skip


def planned(company: str, now: datetime, days: int) -> list[Planned]:
    """The made-up inbox of ``days`` days up to ``now``, oldest first. Example domains only, no names."""
    start = now - timedelta(days=days)
    step = timedelta(days=days) / OFFERS
    offers = [
        ("Fresh ideas for your shop window", "Here are this week's ideas to brighten your shop window."),
        (
            "New spring colours are in",
            "Our spring colours are in. Have a look at the full range on our site.",
        ),
        (
            "Tips to make your shelves stand out",
            "This week we share three tips to help your shelves stand out.",
        ),
        ("Our new range of gift boxes", "Gift boxes in four new sizes are now in our catalogue for you."),
    ]
    out = [
        Planned(
            _mail(
                f"offer-{n}",
                start + n * step + timedelta(hours=1),
                "updates@offers.example.org",
                subject,
                f"Hello {company} team,\n\n{text}\n\nWith best wishes from the offers team.",
            ),
            marked_at=start + n * step + timedelta(hours=3),
        )
        for n, (subject, text) in enumerate(offers)
    ]
    letter = "Hello,\n\nThis is the weekly letter with news from the trade.\n\nUnsubscribe at any time."
    out += [
        Planned(_mail("letter-1", start + timedelta(hours=2), "letters@trade-news.example.net",
                      "This week in the trade", letter, list_id=LIST)),
        Planned(_mail("letter-2", now - timedelta(hours=20), "letters@trade-news.example.net",
                      "This week in the trade: the round-up", letter, list_id=LIST)),
        Planned(_mail("supplier", now - timedelta(hours=26), "dispatch@supplier.example.net",
                      "Your delivery slots for next week",
                      "Hello,\n\nOur van can come on Monday or Thursday next week. Which day suits you?"
                      "\n\nThanks")),
        Planned(_mail("question-1", now - timedelta(hours=6), "client.a@example.com",
                      "Question about delivery times",
                      f"Hello {company},\n\nHow long does delivery take to the city centre?\n\nThank you")),
        Planned(_mail("question-2", now - timedelta(hours=4), "client.b@example.org",
                      "Do you deliver on Saturdays?",
                      "Hi,\n\nCan I have my order delivered on a Saturday morning?\n\nThanks")),
        Planned(_mail("question-3", now - timedelta(hours=2), "client.c@example.net",
                      "Can I change the size of my order?",
                      "Hello,\n\nI ordered the small box. Can I change it to the large one before it"
                      " ships?\n\nThanks")),
        # Looks like a supplier, asks to send money elsewhere: severe (L4), and it stays that way.
        Planned(_mail("bank-change", now - timedelta(hours=1), "accounts@supplier-billing.example.org",
                      "New bank details for your next invoice",
                      "Hello,\n\nOur bank has changed. Please send the next payment for the open invoice"
                      " to our new account from today.\n\nThank you", reply_to="pay@example.net")),
    ]  # fmt: skip
    return sorted(out, key=lambda p: p.message.received_at)


class DemoSeed:
    """Seeds and removes the demo project of one tenant, as one person (an owner)."""

    def __init__(self, db: Database, tenant_id: UUID, person: Principal, *, clock: Clock) -> None:
        self._db = db
        self._tenant = tenant_id
        self._person = person
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.demo_seed")

    async def _opened(self) -> Database:
        return self._db

    # ---- whose project ----------------------------------------------------------------------------------

    async def _ours(self, workspace_id: UUID) -> bool:
        """Whether this tool made the workspace: its ``workspaces.add`` entry says ``demo_seed``."""
        added = await AuditRows(self._db.scoped(self._tenant)).newest(workspace_id, ADDED)
        return added is not None and added.outcome == "allow" and added.details.get("demo_seed") is True

    async def _found(self, slug: str) -> tuple[WorkspaceRow | None, str | None]:
        """The workspace at ``slug`` and its state: ``active``, ``archived``, ``used``; or (None, None)."""
        rows = WorkspaceRows(self._db.scoped(self._tenant))
        for state, listed in (("active", await rows.workspaces()), ("archived", await rows.archived())):
            found = next((w for w in listed if w.slug == slug), None)
            if found is not None:
                return found, state
        return (None, "used") if slug in await rows.slugs() else (None, None)

    def _refuse(self, slug: str, code: str, words: str) -> Refused:
        say(self._log, "demo_seed_refused", project=slug, code=code)
        return Refused(code, words)

    # ---- seeding -----------------------------------------------------------------------------------------

    async def seed(self, slug: str, company: str, days: int) -> Seeded:
        """Make (or reuse) the demo project, play the made-up inbox through, run its lessons round once."""
        name = " ".join(company.split())
        if slug_of(slug) != slug:
            raise self._refuse(slug, "demo_seed.bad_address", "an address is lower-case words joined by -")
        if not name or len(name) > MAX_NAME or not name.isprintable():
            raise self._refuse(slug, "demo_seed.bad_name", f"a company name is 1 to {MAX_NAME} characters")
        if not MIN_DAYS <= days <= MAX_DAYS:
            raise self._refuse(slug, "demo_seed.bad_days", f"--days is {MIN_DAYS} to {MAX_DAYS}")
        found, state = await self._found(slug)
        created = found is None and state is None
        if created:
            found = await self._create(slug, name)
        elif found is None or not await self._ours(found.workspace_id):
            raise self._refuse(
                slug, "demo_seed.not_ours", "that address belongs to a project this tool did not make"
            )
        elif state != "active":
            raise self._refuse(
                slug, "demo_seed.archived", "that demo project is archived; remove it with --remove"
            )
        emails, clicks = await self._play(found, planned(name, self._clock(), days))
        now = self._clock()
        done = await LessonDesk(self._opened, self._tenant, clock=lambda: now).round(found.workspace_id, slug)
        await self._audit("demo_seed.seeded", found.workspace_id, emails=emails, clicks=clicks, days=days,
                          proposed=done.proposed)  # fmt: skip
        say(self._log, "demo_seed_filled", project=slug, count=emails, entries=clicks, waiting=done.proposed)
        return Seeded(found, created, emails, clicks, done.proposed)

    async def _create(self, slug: str, name: str) -> WorkspaceRow:
        """A new workspace at ``slug`` (off, no agents); its ``workspaces.add`` entry says ``demo_seed``."""
        new = WorkspaceRow(workspace_id=uuid4(), slug=slug, name=name)
        now = self._clock()
        # The new workspace's id is made right here, so this is the door for its own handle.
        await WorkspaceRows(self._db.scoped(self._tenant, new.workspace_id)).create(
            new, github=None, by=self._person.actor, at=now
        )
        details = {"verdict": LifecycleVerdict.DONE.value, "slug": slug, "repo": None, "demo_seed": True}
        await self._ledger.record(self._draft(ADDED, new.workspace_id, now, self._person.actor, details))
        say(self._log, "demo_seed_created", project=slug, actor=self._person.actor)
        return new

    async def _play(self, workspace: WorkspaceRow, inbox: Sequence[Planned]) -> tuple[int, int]:
        """Keep, sort and mark the inbox in time order; how many emails were new, how many clicks marked."""
        here = self._db.scoped(self._tenant, workspace.workspace_id)
        row = _mailbox(self._tenant, workspace.workspace_id, self._clock())
        events = [(p.message.received_at, 0, p) for p in inbox]
        events += [(p.marked_at, 1, p) for p in inbox if p.marked_at is not None]
        ids: dict[str, UUID] = {}
        emails = clicks = 0
        for at, kind, item in sorted(events, key=lambda e: (e[0], e[1])):
            key = item.message.message_id
            if kind == 0:
                kept = await self._receive(here, item.message, at, row, workspace.slug)
                if kept is not None:
                    ids[key], emails = kept, emails + 1
            elif key in ids:
                clicks += await self._mark(workspace.workspace_id, ids[key], at)
        return emails, clicks

    async def _receive(
        self, here: Scoped, message: MailMessage, at: datetime, row: ConnectionRow, slug: str
    ) -> UUID | None:
        """Keep one email as the reader would (audited), then sort it by the real rules; its id if new."""
        audit = self._ledger.chained(
            self._draft("demo_seed.email_added", row.project_id, at, TOOL, {"count": 1})
        )
        if not await EmailMessages(here).save_poll(
            CONNECTOR, [message], history_id=None, code="email.read_ok", at=at, audit=audit
        ):
            return None  # kept by an earlier run: left as it is
        # Its id, as triage sees it (the subjects of the made-up inbox are all different).
        waiting = next(
            w
            for w in await EmailTriageRows(here).waiting(CONNECTOR)
            if (w.sender, w.subject) == (message.sender, message.subject)
        )
        sorted_at = at + timedelta(minutes=1)
        triage = TriageJob(StoreTriage(self._db.scoped(self._tenant), self._ledger), None, None,
                           clock=lambda: sorted_at)  # fmt: skip
        await triage.round(row, slug)
        return waiting.id

    async def _mark(self, workspace_id: UUID, message_id: UUID, at: datetime) -> int:
        """The person's Not important click on one email, through the Email tab's desk; 1 if it marked."""
        desk = EmailNeedsYouDesk(self._opened, self._tenant, clock=lambda: at)
        done = await desk.mark(workspace_id, self._person.in_workspace(workspace_id), message_id,
                               EmailMark.NOT_IMPORTANT)  # fmt: skip
        return 1 if done.marked else 0

    # ---- removing ----------------------------------------------------------------------------------------

    async def remove(self, slug: str) -> LifecycleVerdict:
        """Archive (if active) and erase this tool's demo project, through the normal rules."""
        found, state = await self._found(slug)
        if found is None or not await self._ours(found.workspace_id):
            raise self._refuse(
                slug, "demo_seed.not_ours", "there is no demo project of this tool at that address"
            )
        control = WorkspaceControl(self._db, self._tenant, self._clock)
        archived = LifecycleVerdict.NOT_ACTIVE
        if state == "active":
            removal = await control.archive(
                found.workspace_id,
                principal=self._person,
                channel=Channel.DASHBOARD,
                step_up_at=self._clock(),
            )
            archived = removal.verdict
        erased = await control.erase(
            found.workspace_id, principal=self._person, channel=Channel.DASHBOARD, step_up_at=self._clock()
        )
        await self._audit("demo_seed.removed", found.workspace_id, via="terminal", passkey=False,
                          archive=archived.value, erase=erased.value)  # fmt: skip
        say(self._log, "demo_seed_removed", project=slug, verdict=erased.value)
        return erased

    # ---- audit -------------------------------------------------------------------------------------------

    async def _audit(self, action: str, workspace_id: UUID, **details: str | int | bool | None) -> None:
        await self._ledger.record(
            self._draft(action, workspace_id, self._clock(), self._person.actor, details)
        )

    def _draft(  # what, where, when, who and the counts
        self,
        action: str,
        workspace_id: UUID,
        at: datetime,
        actor: str,
        details: Mapping[str, str | int | bool | None],
    ) -> AuditDraft:
        return AuditDraft(
            at=at, actor=actor, action=action, outcome=AuditOutcome.ALLOW, reason_code="demo_seed.done",
            correlation_id=uuid4(), project_id=workspace_id, target_ref=f"workspace:{workspace_id}",
            details=dict(details),
        )  # fmt: skip


def _mailbox(tenant_id: UUID, workspace_id: UUID, at: datetime) -> ConnectionRow:
    """Where triage reads the demo's emails: the workspace's Gmail emails. No connection is made or kept."""
    return ConnectionRow(
        id=uuid4(), tenant_id=tenant_id, project_id=workspace_id, connector=CONNECTOR, status="live",
        settings={}, connected_by=TOOL, connected_at=at, rotated_at=None, status_by=TOOL, status_at=at,
        last_probe_at=at, last_probe_codes=(), last_read_at=None, last_read_code=None, created_at=at,
        updated_at=at,
    )  # fmt: skip


async def person_of(db: Database, tenant_id: UUID, user_id: UUID | None) -> Principal:
    """Who runs it: ``user_id`` or the tenant's first owner; refused unless an owner of the whole tenant."""
    found = await owner_of(db, tenant_id) if user_id is None else await principal_of(db, tenant_id, user_id)
    if found is None or found.tenant_role is not Role.OWNER:
        raise Refused("demo_seed.not_owner", "only an owner of the whole tenant may run the demo seed")
    return found


async def run_seed(url: SecretStr, ns: argparse.Namespace, *, tenant: UUID, clock: Clock) -> list[str]:
    """The lines to print after seeding or removing (refusals raise :class:`Refused`)."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=4))
    try:
        seed = DemoSeed(db, tenant, await person_of(db, tenant, ns.person), clock=clock)
        if ns.remove:
            verdict = await seed.remove(ns.workspace)
            if verdict is not LifecycleVerdict.DONE:
                return [f"demo-seed: {ns.workspace} could not be erased ({verdict.value})."]
            return [
                f"demo-seed: the demo project {ns.workspace} was archived and erased; its address stays used."
            ]
        done = await seed.seed(ns.workspace, ns.company, ns.days)
        return [
            f"demo-seed: {'made' if done.created else 'reused'} the demo project {ns.workspace}.",
            f"demo-seed: {done.emails} new made-up email(s), {done.clicks} Not important click(s); "
            f"the lessons round proposed {done.proposed} lesson(s) (see Proposals, Lessons).",
            "demo-seed: restart the dashboard if it is running, so it lists the project.",
        ]
    finally:
        await db.close()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--workspace", required=True, help="the demo project's address (lower-case words and -)"
    )
    parser.add_argument("--company", default="", help="the made-up company's name (never a real one)")
    parser.add_argument(
        "--days", type=int, default=5, help=f"days of made-up email ({MIN_DAYS} to {MAX_DAYS})"
    )
    parser.add_argument(
        "--person", type=UUID, default=None, help="the owner's user id (default: the first owner)"
    )
    parser.add_argument("--remove", action="store_true", help="archive and erase the demo project")
    parser.add_argument(
        "--from-credentials",
        action="store_true",
        help="use the server's database through the systemd credentials (run with the service's credentials)",
    )
    return parser


async def _server_url(environ: Mapping[str, str], set_up: SetUp) -> SecretStr:
    """The server database's app address from the service's credentials (raises NotReadyError)."""
    if not environ.get(server_core.CREDENTIALS):
        raise server_core.NotReadyError(
            "no credentials from systemd; run this with the service's credentials"
        )
    creds = server_core.credentials(Path(environ[server_core.CREDENTIALS]))
    if not creds.get(server_core.DB_PASSWORD):
        raise server_core.NotReadyError(f"the credential {server_core.DB_PASSWORD} is missing")
    return await set_up(server_core.admin_url(creds[server_core.DB_PASSWORD]))


def main(  # noqa: PLR0913  # the real world (env, database, clock) is injectable for tests
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    prepare: Prepare = laptop_db.prepare,
    set_up: SetUp = laptop_db.set_up,
    clock: Clock = utc_now,
    tenant: UUID = laptop_db.LAPTOP_TENANT,
) -> int:
    """Seed (or remove) the demo project and say what happened; 1 (after saying why) if it did not."""
    ns = _parser().parse_args(argv)
    if not ns.remove and not ns.company.strip():
        print("demo-seed: give the made-up company's name with --company.")
        return 1
    outer = os.environ if environ is None else environ

    async def run() -> list[str] | None:
        url = await (_server_url(outer, set_up) if ns.from_credentials else prepare())
        return None if url is None else await run_seed(url, ns, tenant=tenant, clock=clock)

    try:
        lines = asyncio.run(run())
    except Refused as exc:
        print(f"demo-seed: refused ({exc.code}): {exc}. Nothing was changed.")
        return 1
    except server_core.NotReadyError as exc:
        print(f"demo-seed: not started: {exc}.")
        return 1
    except StoreError as exc:
        print(f"demo-seed: the database could not be used ({exc.code.value}).")
        return 1
    if lines is None:
        print("demo-seed: the laptop database is not running. Start it: python -m tools.laptop_db up")
        return 1
    for line in lines:
        print(line)
    return 1 if "could not be erased" in lines[0] else 0


if __name__ == "__main__":
    sys.exit(main())
