"""Four made-up projects for the fact sheets' tests, and one job that serves them all (31 Dec 2026).

- **garden**: everything connected; its code moves (tests push to it).
- **library**: nothing connected.
- **harbour**: everything connected, and every source fails.
- **bakery**: like garden, with its own repository and key.

The outside world is a pretend GitHub per project (each answers its own key only) and made-up cards.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.fact_standing import Link, Service
from agentzaaheen.core.api.summary import DailySummary, SourceFact
from agentzaaheen.core.api.views import (
    Card,
    Count,
    Entry,
    Health,
    Metric,
    ModelList,
    Money,
    NotKnown,
    Percent,
    ProjectDetail,
    ProjectSummary,
    Tone,
)
from agentzaaheen.core.llm_gateway.cloud_check import KnownNames
from agentzaaheen.core.llm_gateway.route import FixedNames, NameSource
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.policy.fact_sheets import Start
from agentzaaheen.core.scheduler import Schedule
from agentzaaheen.core.store import NewSheet, SheetRow, StoreError, StoreErrorCode, SummaryRow, WorkspaceRow
from tests.fixtures.pretend_github import PretendGitHub
from tools.dashboard_fact_sheets import LaptopFactSheets, SheetSources
from tools.dashboard_github_keys import GitHubKeys
from tools.fact_sheet_code import ProjectCode

ZONE = ZoneInfo("Asia/Dubai")
START = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
MORNING = datetime(2026, 12, 10, 4, 0, tzinfo=UTC)  # 08:00 in the owner's zone
NIGHT = MORNING.replace(hour=16)  # 20:00 there: the first agent of the night
DAY = date(2026, 12, 10)
GARDEN, LIBRARY, HARBOUR, BAKERY = (
    WorkspaceRow(UUID(int=0xA0 + n), slug, slug.title())
    for n, slug in enumerate(("garden", "library", "harbour", "bakery"))
)
EVERYONE = (GARDEN, LIBRARY, HARBOUR, BAKERY)
SERVICES = (
    Service("github", "GitHub", "Code", "github"),
    Service("shop-pay", "ShopPay", "Revenue", "shop-pay"),
    Service("basement", "Basement", "Backend", "basement"),
    Service("watcher", "Watcher", "Health", "watcher"),
    Service("mailman", "Mailman", "Email"),
)
SOON = "<div><h3>{}</h3><span>Soon</span><p>Something good for you and your neighbours.</p></div>"
LIVE = "<div><h3>{}</h3><p>Something good for you and your neighbours.</p></div>"
FILES = {
    "README.md": "# A made-up product",
    "docs/pricing.md": "# Pricing",
    "src/pages/index.tsx": f"export default () => <main>{SOON.format('Seed swap')}</main>",
    "src/pages/plants.tsx": "// plants\nexport default () => <h1>Plants</h1>",
    "package.json": '{"dependencies": {"stripe": "1"}}',
}


def down() -> StoreError:
    return StoreError(StoreErrorCode.UNAVAILABLE, "down")


@dataclass
class Clock:
    at: datetime = MORNING

    def __call__(self) -> datetime:
        return self.at

    def later(self, **span: float) -> None:
        self.at += timedelta(**span)


@dataclass
class Vault:
    """Each project's own GitHub connection. ``locked``: the vault cannot be opened just now."""

    repos: dict[UUID, tuple[str, SecretStr]]
    locked: bool = False

    async def connection(self, workspace_id: UUID) -> tuple[str, SecretStr] | None:
        if self.locked:
            raise down()
        return self.repos.get(workspace_id)

    async def ends(self, workspace_id: UUID) -> datetime | None:
        return None

    async def workspaces(self) -> list[WorkspaceRow]:
        return list(EVERYONE)


class Kept:
    """An in-memory stand-in for ``FactSheetControl``; ``fail`` makes the database unreachable."""

    def __init__(self) -> None:
        self.rows: dict[str, list[SheetRow]] = {}  # by project, the oldest first
        self.fail = False
        self.writes = 0

    def made(self) -> set[str]:
        """The projects that have a sheet."""
        return {slug for slug, rows in self.rows.items() if rows}

    def _of(self, workspace: WorkspaceRow) -> list[SheetRow]:
        if self.fail:
            raise down()
        return self.rows.setdefault(workspace.slug, [])

    async def save(self, workspace: WorkspaceRow, new: NewSheet) -> None:
        rows = self._of(workspace)
        rows[:] = [row for row in rows if row.used_at is not None]
        self.writes += 1
        rows.append(
            SheetRow(new.sheet_id, new.day, new.made_at, None, None, new.sheet, new.base, new.checkpoint)
        )

    async def use(
        self, workspace: WorkspaceRow, sheet_id: UUID, *, at: datetime, night: bool
    ) -> SheetRow | None:
        rows = self._of(workspace)
        for place, row in enumerate(rows):
            if row.sheet_id == sheet_id:
                night_at = row.night_at or (at if night else None)
                rows[place] = replace(row, used_at=row.used_at or at, night_at=night_at)
                return rows[place]
        return None

    async def get(self, workspace: WorkspaceRow, sheet_id: UUID) -> SheetRow | None:
        return next((row for row in self._of(workspace) if row.sheet_id == sheet_id), None)

    async def newest(self, workspace: WorkspaceRow) -> SheetRow | None:
        return max(self._of(workspace), key=lambda row: row.made_at, default=None)

    async def last_night(self, workspace: WorkspaceRow) -> SheetRow | None:
        nights = [row for row in self._of(workspace) if row.night_at is not None]
        return max(nights, key=lambda row: row.night_at or row.made_at, default=None)

    async def forget(self, workspace: WorkspaceRow, now: datetime, *, archived: bool = False) -> int:
        rows, last = self._of(workspace), None if archived else await self.last_night(workspace)
        old = [r for r in rows if (r.used_at or r.made_at) < now - timedelta(days=90) and r != last]
        rows[:] = [row for row in rows if row not in old]
        return len(old)


class NoList:
    """The name source of an owner who never set up the list of customers' names."""

    async def known_names(self) -> KnownNames | None:
        return None


@dataclass
class World:
    """The outside world of all four projects; tests change it and move the clock."""

    clock: Clock = field(default_factory=Clock)
    links_down: bool = False
    names_down: bool = False
    history_down: bool = False
    customers: tuple[str, ...] | None = ()  # None: the owner never set up the list of names
    approved: tuple[str, ...] | None = ("README.md",)  # None: no setup was approved
    documents_down: bool = False
    # When the agents of every project start (``None``: their schedules cannot be read): 20:00 each day.
    starts: Sequence[Start] | None = ((time(20, 0), 127),)
    archived: Sequence[WorkspaceRow] = ()
    slow: str | None = None  # this project's GitHub never answers
    asked: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.github = {w.slug: PretendGitHub(f"owner/{w.slug}", START) for w in (GARDEN, HARBOUR, BAKERY)}
        for one in self.github.values():
            one.push(FILES, "First")
        self.vault = Vault(
            {
                w.workspace_id: (f"owner/{w.slug}", SecretStr(f"key-of-{w.slug}"))
                for w in EVERYONE
                if w != LIBRARY
            }
        )

    # ---- the outside world

    async def serve(self, request: httpx.Request) -> httpx.Response:
        """Each repository answers only its own project's key."""
        slug = request.headers["Authorization"].removeprefix("Bearer key-of-")
        if slug == self.slow:
            await asyncio.sleep(3600)
        self.asked.append(f"{slug} {request.url.path}")
        if not request.url.path.startswith(f"/repos/owner/{slug}"):
            return httpx.Response(404)
        return self.github[slug].serve(request)

    def projects(self) -> tuple[ProjectSummary, ...]:
        return ()

    def models(self) -> ModelList:
        raise NotImplementedError

    def project(self, slug: str) -> ProjectDetail | None:
        cards = () if slug == LIBRARY.slug else _cards(self.clock(), broken=slug == HARBOUR.slug)
        about = ProjectSummary(id=slug, name=slug.title(), summary="", health=Health.OK, escalations=0,
                               sample=False)  # fmt: skip
        return ProjectDetail(project=about, cards=cards)

    async def links(self, workspace: WorkspaceRow) -> Mapping[str, Link]:
        if self.links_down:
            raise down()
        if workspace == LIBRARY:
            return {}
        status, code = ("failing", "net.server_error") if workspace == HARBOUR else ("live", "read.ok")
        return {one.id: Link(status, self.clock(), code) for one in SERVICES}

    async def earlier(self, workspace: WorkspaceRow, until: date, days: int) -> Sequence[SummaryRow]:
        if self.history_down:
            raise down()
        if workspace == LIBRARY:
            return []
        day = until - timedelta(days=1)
        mrr = Metric(label="MRR", value=Money(minor=90_000, currency="USD"))
        kept = DailySummary(
            workspace=workspace.slug, name=workspace.name, day=day, made_at=START, window_start=START,
            health=Health.OK, unread=(), sample_left_out=(), changes=(),
            sources=(SourceFact(card="shop-pay", title="Revenue", metrics=(mrr,), flagged=()),),
        )  # fmt: skip
        made_at = datetime.combine(day, time(1, 0), UTC)
        return [SummaryRow(day, made_at, kept.model_dump(mode="json"))][:days]

    async def names(self) -> NameSource:
        if self.names_down:
            raise down()
        if self.customers is None:
            return NoList()
        return FixedNames(KnownNames.of(self.customers, lambda text: text.encode()))

    async def documents(self, _workspace: WorkspaceRow) -> tuple[str, ...] | None:
        if self.documents_down:
            raise down()
        return self.approved

    async def scheduled(self, _workspace: WorkspaceRow) -> Sequence[Start]:
        if self.starts is None:
            raise down()
        return self.starts

    async def gone(self) -> Sequence[WorkspaceRow]:
        return self.archived

    async def proposals(self, workspace_id: UUID) -> int:
        if workspace_id == HARBOUR.workspace_id:
            raise down()
        return 2 if workspace_id == GARDEN.workspace_id else 0

    async def saved(self) -> Mapping[str, str]:
        return {}

    async def schedule(self) -> Schedule:
        return Schedule(zone=ZONE, gather_at=time(5, 0))

    # ---- the job

    def job(self, control: object, *, settle_s: float = 0) -> LaptopFactSheets:
        """A new job over this world, as after a start of the dashboard. ``control`` keeps the sheets."""

        async def opened() -> object:
            return control

        world = self

        class Directory:
            def all(self) -> Sequence[WorkspaceRow]:
                return [one for one in EVERYONE if one not in world.archived]

        code = ProjectCode(GitHubKeys(vault=self.vault), self.saved, httpx.MockTransport(self.serve))
        return LaptopFactSheets(
            control=opened,  # type: ignore[arg-type]  # the real one, or a stand-in kept in memory
            directory=Directory(),
            clock=self.clock,
            schedule=self.schedule,
            settle_s=settle_s,
            archived=self.gone,
            sources=SheetSources(
                portfolio=self, services=SERVICES, links=self.links, code=code, earlier=self.earlier,
                names=self.names, documents=self.documents, starts=self.scheduled,
                waiting={"proposals of agents wait for a person's approval": self.proposals},
            ),
        )  # fmt: skip


def _cards(now: datetime, *, broken: bool) -> tuple[Card, ...]:
    read = now - timedelta(minutes=15)
    if broken:
        gone = Metric(label="MRR", value=NotKnown(reason="net.server_error"))
        said = Entry(text="It could not be read.", tone=Tone.WARN)
        return tuple(
            Card(id=i, title=t, source=s, freshness=Freshness.NEVER, sample=False, metrics=(gone,),
                 entries=(said,))
            for i, t, s in (("shop-pay", "Revenue", "ShopPay"), ("basement", "Backend", "Basement"),
                            ("github", "Code", "GitHub"), ("watcher", "Uptime", "Watcher"))
        )  # fmt: skip

    def card(name: str, title: str, source: str, line: str, *metrics: Metric) -> Card:
        return Card(id=name, title=title, source=source, freshness=Freshness.FRESH, last_success_at=read,
                    sample=False, metrics=metrics, entries=(Entry(text=line, tone=Tone.OK),))  # fmt: skip

    return (
        card("github", "Code", "GitHub", "Newest build on main passed (3f9c2ab)",
             Metric(label="Open issues", value=Count(value=5)),
             Metric(label="Open pull requests", value=Count(value=1)),
             Metric(label="Failing workflows", value=Count(value=0), detail="main, latest run of each")),
        card("shop-pay", "Revenue", "ShopPay", "Payments work",
             Metric(label="MRR", value=Money(minor=96_000, currency="USD")),
             Metric(label="Active subscribers", value=Count(value=41)),
             Metric(label="Payments this month", value=Count(value=17), detail="This month")),
        card("basement", "Backend", "Basement", "All 5 services healthy",
             Metric(label="Services healthy", value=Count(value=5), detail="of 5 services"),
             Metric(label="Disk used", value=Percent(basis_points=4_210), detail="of 8.0 GB")),
        card("watcher", "Uptime", "Watcher", "All 3 addresses answered as they should",
             Metric(label="Up", value=Count(value=3), detail="of 3 addresses"),
             Metric(label="Down", value=Count(value=0))),
    )  # fmt: skip
