"""A hosted backend that pauses or breaks reaches the owner once, for every project (30 Dec 2026).

Two made-up projects, ``acme`` and ``bolt``, each with its own Supabase project and token; the vendor and the
phone service are fake transports. No live API is ever called.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from email.header import decode_header, make_header
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.api.live import LivePortfolio
from agentzaaheen.core.api.sample import SamplePortfolio
from agentzaaheen.core.api.summary import briefing
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.net.push import MAX_LINES_BYTES
from agentzaaheen.core.notify import Alert, BackendNews, alert_token, backends_message
from agentzaaheen.core.sdk import (
    BackendHealth,
    BackendState,
    CardRecipe,
    Expect,
    FindingKind,
    ProjectState,
    ServiceHealth,
    Severity,
    SiteCheck,
    UptimeReport,
)
from agentzaaheen.core.sdk.backend_watch import (
    BackendChange,
    BackendLook,
    BackendVendor,
    Mark,
    Stand,
    advance,
)
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.plugins.agents.monitoring import Note, watch_backend
from agentzaaheen.plugins.connectors import supabase
from tests.unit.test_log_door_lines import lines
from tools.dashboard import _held_by
from tools.dashboard_backends import (
    DAY,
    GAPS,
    LOOK_EVERY_S,
    QUIET,
    STATE_FILE,
    HeldReads,
    LaptopBackends,
    _Due,
    _groups,
)
from tools.dashboard_reread import Reread
from tools.dashboard_supabase import SUPABASE_SCHEDULE, TICK, SupabaseProject, supabase_portfolio

START = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
ACME = WorkspaceRow(UUID(int=1), "acme", "Acme")
BOLT = WorkspaceRow(UUID(int=2), "bolt", "Bolt")
REFS = {"acme": "acmeacmeacme", "bolt": "boltboltbolt"}
TOPIC = SecretStr("a-made-up-topic-0001")
FIVE = timedelta(minutes=5)


class Outside:
    """The vendor and the phone service: each project's status (or a failure), and what the phone got."""

    def __init__(self, **status: str | int) -> None:
        self.status: dict[str, str | int] = {"acme": "ACTIVE_HEALTHY", "bolt": "ACTIVE_HEALTHY", **status}
        self.phone: list[tuple[str, str]] = []
        self.phone_down = False
        self.asked: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "ntfy.sh":
            if self.phone_down:
                return httpx.Response(503)
            title = str(make_header(decode_header(request.headers["Title"])))
            self.phone.append((title, request.content.decode()))
            return httpx.Response(200, json={})
        self.asked.append((request.method, request.url.path))
        project = next(p for p, ref in REFS.items() if f"/{ref}" in request.url.path)
        status = self.status[project]
        if isinstance(status, int):
            return httpx.Response(status, json={})
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json=[{"name": "db", "healthy": True}])
        if request.url.path.endswith(REFS[project]):
            return httpx.Response(200, json={"status": status, "name": "<script>words of theirs"})
        return httpx.Response(200, json={"result": []} if "usage" in request.url.path else {})


class App:
    """The dashboard's parts for the list: read every 5 minutes, looked at after each read."""

    def __init__(
        self,
        outside: Outside,
        state: Path,
        now: datetime = START,
        *,
        names: tuple[str, str] = ("Acme", "Bolt"),
        topic: SecretStr | None = TOPIC,
    ) -> None:
        self.rows: tuple[WorkspaceRow, ...] = (
            WorkspaceRow(UUID(int=1), "acme", names[0]),
            WorkspaceRow(UUID(int=2), "bolt", names[1]),
        )
        self.topic = topic
        self.outside = outside
        self.state = state
        self.now = now
        self.live = True
        self.told: list[Alert] = []
        self.start()

    def start(self) -> None:
        """Start (or start again): what was only in memory is gone."""
        held, reads = HeldReads("supabase", SUPABASE_SCHEDULE), list[Reread]()
        listed = {p: SupabaseProject(ref=ref, token_env=f"READ_{p.upper()}_TOKEN") for p, ref in REFS.items()}
        env = {f"READ_{p.upper()}_TOKEN": f"made-up-{p}" for p in REFS}
        transport = httpx.MockTransport(self.outside)
        base = LivePortfolio(SamplePortfolio(START), names=lambda: {"acme": "Acme", "bolt": "Bolt"})
        for project in REFS:  # a card for the list's one to replace, as the sample has for its projects
            base.fail(project, "supabase", "source.auth")
        supabase_portfolio(
            base, listed, env, clock=lambda: self.now, transport=transport, reads=reads, held=held
        )
        self.reread = reads[0]
        self.backends = LaptopBackends(
            held=(held.of,),
            directory=WorkspaceDirectory(self.rows),
            clock=lambda: self.now,
            topic=self.topic,
            transport=transport,
            may_send=lambda: self.live,
            on_alerts=self.told.extend,
            state=self.state / STATE_FILE,
        )
        asyncio.run(self.backends.round())

    def reread_now(self) -> None:
        async def once() -> None:
            await self.reread.read()

        asyncio.run(once())

    def read(self, times: int = 1, **status: str | int) -> list[str]:
        """``times`` reads, 5 minutes apart, each looked at twice; the titles the phone got meanwhile."""
        self.outside.status |= status
        before = len(self.outside.phone)

        for _ in range(times):
            self.now += FIVE
            self.reread_now()
            asyncio.run(self.backends.round())
            asyncio.run(self.backends.round())
        return [title for title, _ in self.outside.phone[before:]]


PAUSED = "Agent Zaaheen: Acme's backend is paused"
BACK = "Agent Zaaheen: Acme's backend is healthy again"
UNREAD = "Agent Zaaheen: Acme's backend cannot be read"


def test_a_pause_is_told_once_stays_quiet_and_its_end_is_told_once(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    assert app.outside.phone == []  # both healthy at the first look: nothing to say
    assert app.read(acme="INACTIVE") == [PAUSED]
    message = app.outside.phone[-1][1]
    assert "last fine 30 Dec 09:00 UTC, first seen 30 Dec 09:05 UTC" in message
    assert "To start it again, open it in the Supabase dashboard and choose Resume project." in message
    assert app.read(times=20) == []
    assert app.read(acme="RESTORING") == []  # neither paused nor fine yet
    assert app.read(acme="ACTIVE_HEALTHY") == []  # one read can catch a blip
    assert app.read() == [BACK]
    assert app.read(times=20) == []


def test_a_restart_while_paused_repeats_nothing_and_the_end_is_still_told(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    assert app.read(acme="INACTIVE") == [PAUSED]
    sent = len(app.outside.phone)
    for _ in range(3):
        app.now += timedelta(hours=7)
        app.start()
    assert app.read(times=3) == []
    assert len(app.outside.phone) == sent
    app.read(acme="ACTIVE_HEALTHY")
    app.start()  # between the two reads that confirm it
    assert app.read() == [BACK]


def test_already_paused_at_the_first_look_is_told_once_with_no_made_up_time(tmp_path: Path) -> None:
    app = App(Outside(acme="INACTIVE"), tmp_path)
    assert [title for title, _ in app.outside.phone] == [PAUSED]
    assert "first seen 30 Dec 09:00 UTC, already so at the first look" in app.outside.phone[0][1]
    app.start()
    assert app.read(times=10) == []


def test_one_failed_read_says_nothing_and_two_say_unread_never_paused(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    assert app.read(acme=400) == []
    assert app.read(acme="ACTIVE_HEALTHY") == []
    assert app.read(times=2, acme=400) == [UNREAD]
    assert "How it stands is unknown." in app.outside.phone[-1][1]
    assert app.read(times=5) == []
    assert app.read(acme="INACTIVE") == [PAUSED]  # now it is known
    assert app.read(times=5, acme=400) == []  # paused was told; not reading it adds nothing
    assert app.read(acme="INACTIVE") == []


def test_unhealthy_needs_two_reads_and_an_unknown_state_is_never_fine_or_paused(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    assert app.read(acme="ACTIVE_UNHEALTHY") == []
    assert app.read() == ["Agent Zaaheen: Acme's backend is unhealthy"]
    fresh = App(Outside(), tmp_path / "other")
    unknown = "Agent Zaaheen: Acme's backend is in an unknown state"
    assert fresh.read(times=2, acme="A_NEW_WORD") == [unknown]


def test_two_projects_never_see_or_hide_each_other(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    assert app.read(acme="INACTIVE") == [PAUSED]
    assert app.read(bolt="INACTIVE") == ["Agent Zaaheen: Bolt's backend is paused"]
    (acme,), (bolt,) = app.backends.looks("acme"), app.backends.looks("bolt")
    assert acme[1].health is not None
    assert bolt[1].health is not None
    assert (acme[1].health.project_ref, bolt[1].health.project_ref) == (REFS["acme"], REFS["bolt"])
    assert app.backends.looks("cord") == ()  # a project with no backend
    assert {a.project_id for a in app.told} == {"acme", "bolt"}


def test_nothing_of_the_vendors_words_leaves_and_only_reads_are_made(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.read(acme="INACTIVE")
    app.read(acme="ACTIVE_HEALTHY")
    sent = " ".join(f"{title} {body}" for title, body in app.outside.phone)
    kept = (tmp_path / STATE_FILE).read_text(encoding="utf-8")
    for secret in ("script", *REFS.values(), "made-up"):
        assert secret not in sent
        assert secret not in kept
    assert "acme" not in kept
    assert {method for method, _ in app.outside.asked} == {"GET"}


# ---- told means sent


def minutes(app: App, count: int) -> list[str]:
    """``count`` minutes with a look in each and a read every fifth; the titles the phone got."""
    before = len(app.outside.phone)
    for n in range(1, count + 1):
        app.now += timedelta(minutes=1)
        if n % 5 == 0:
            app.reread_now()
        asyncio.run(app.backends.round())
    return [title for title, _ in app.outside.phone[before:]]


def test_an_alert_that_did_not_go_out_is_tried_later_and_later_and_never_counts_as_told(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = App(Outside(), tmp_path)
    app.outside.phone_down = True
    assert app.read(times=60, acme="INACTIVE") == []  # five hours
    assert lines(capsys, "backend_told") == []
    (line,) = app.backends.lines(START)
    assert line.endswith("The phone alert about it has not gone out.")
    app.outside.phone_down = False
    assert minutes(app, int(GAPS[-1] / timedelta(minutes=1))) == [PAUSED]
    assert len(lines(capsys, "backend_told")) == 1
    app.start()
    assert app.read(times=5) == []


def test_each_failed_send_waits_longer_than_the_last_up_to_an_hour(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = App(Outside(), tmp_path)
    app.outside.phone_down = True
    app.read(acme="INACTIVE")
    minutes(app, 240)
    waits = [line["delay_s"] for line in lines(capsys, "backend_not_told")]
    assert waits[: len(GAPS)] == [int(gap.total_seconds()) for gap in GAPS]
    assert set(waits[len(GAPS) :]) == {3600}


def test_a_trouble_that_ended_untold_is_told_with_its_end_never_as_an_end_alone(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.outside.phone_down = True
    app.read(times=3, acme="INACTIVE")
    app.read(times=3, acme="ACTIVE_HEALTHY")
    app.outside.phone_down = False
    app.start()  # also after a restart
    ((title, message),) = app.outside.phone
    assert title == "Agent Zaaheen: Acme's backend was paused and is healthy again"
    assert "trouble first seen 30 Dec 09:05 UTC, healthy again 30 Dec 09:" in message
    assert app.read(times=5) == []


def test_a_trouble_over_for_more_than_a_day_is_no_news(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.outside.phone_down = True
    app.read(times=2, acme="INACTIVE")
    app.read(times=2, acme="ACTIVE_HEALTHY")
    app.now += DAY
    app.outside.phone_down = False
    assert app.read(times=3) == []


def test_in_standby_nothing_is_sent_and_nothing_counts_as_told(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.live = False
    assert app.read(times=5, acme="INACTIVE") == []
    app.live = True
    assert app.read() == [PAUSED]  # still so when this copy goes live


def test_other_news_is_tried_at_once_whatever_the_last_gap_was(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.outside.phone_down = True
    app.read(times=60, acme="INACTIVE")  # hours of failed sends: the next try is an hour away
    app.outside.phone_down = False
    assert app.read(acme="RESTORE_FAILED") == ["Agent Zaaheen: Acme's backend failed to start or pause"]


def test_the_message_names_the_project_in_full_even_when_its_title_is_shortened(tmp_path: Path) -> None:
    name = "Northern Emirates Logistics and Trading Company, Dubai branch office number two"
    app = App(Outside(), tmp_path, names=(name, "Bolt"))
    app.read(acme="RESTORE_FAILED")
    ((title, message),) = app.outside.phone
    assert name not in title
    assert message.startswith(f"{name}'s backend failed to start or pause. Supabase: last fine")


def test_a_project_that_is_removed_leaves_nothing_in_the_file(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.read(acme="INACTIVE", bolt="INACTIVE")
    app.rows = app.rows[1:]
    app.start()
    kept = json.loads((tmp_path / STATE_FILE).read_text(encoding="utf-8"))["backends"]
    assert list(kept) == [alert_token("bolt", "supabase")]


# ---- one project never stops another


@pytest.mark.parametrize("name", ["Café Crème", "مشروع التجارة", "Shop 👩‍👩‍👧 🇦🇪", "A" * 80, "م" * 80])
@pytest.mark.parametrize("odd_first", [True, False])
def test_a_name_in_any_script_is_told_once_and_the_other_project_too(
    tmp_path: Path, name: str, odd_first: bool
) -> None:
    app = App(Outside(), tmp_path, names=(name, "Bolt") if odd_first else ("Bolt", name))
    assert len(app.read(acme="RESTORE_FAILED")) == 1
    assert len(app.read(bolt="INACTIVE")) == 1
    assert app.read(times=5) == []
    titles = [title for title, _ in app.outside.phone]
    assert sum(title.startswith(f"Agent Zaaheen: {name[:8]}") for title in titles) == 1
    assert sum(title.startswith("Agent Zaaheen: Bolt's backend") for title in titles) == 1


def test_a_project_that_cannot_be_judged_never_hides_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = App(Outside(), tmp_path)
    real = app.backends.looks

    def looks(project: str) -> tuple[tuple[BackendVendor, BackendLook], ...]:
        if project == "acme":
            raise RuntimeError("odd")
        return real(project)

    app.backends.looks = looks  # type: ignore[method-assign]
    assert app.read(acme="INACTIVE", bolt="INACTIVE") == ["Agent Zaaheen: Bolt's backend is paused"]
    assert {line["project"] for line in lines(capsys, "backend_unjudged")} == {"acme"}


def test_a_project_whose_name_may_not_leave_holds_back_only_itself(tmp_path: Path) -> None:
    secret = "sk-ant-" + "api03-" + "Ab1" * 12  # shaped like a key: the push client never sends one
    app = App(Outside(), tmp_path, names=(secret, "Bolt"))
    assert app.read(acme="INACTIVE", bolt="INACTIVE") == ["Agent Zaaheen: Bolt's backend is paused"]


def test_a_topic_that_cannot_be_used_ends_nothing_and_is_never_told(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = App(Outside(acme="INACTIVE"), tmp_path, topic=SecretStr("short"))
    assert app.read(times=2) == []
    app.topic = TOPIC  # put right on the page
    app.start()
    assert [title for title, _ in app.outside.phone] == [PAUSED]
    assert len(lines(capsys, "backend_told")) == 1


def test_what_was_sent_is_kept_before_the_next_message_goes(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    kept: list[str] = []
    real = app.backends._send

    async def send(news: Sequence[BackendNews]) -> str | None:
        kept.append((tmp_path / STATE_FILE).read_text(encoding="utf-8"))
        return "net.blocked" if len(news) > 1 else await real(news)

    app.backends._send = send  # type: ignore[method-assign]
    assert len(app.read(acme="INACTIVE", bolt="INACTIVE")) == 2  # refused together, so one by one
    assert kept[1].count('"told": "paused"') == 0
    assert kept[2].count('"told": "paused"') == 1  # the first was on disk before the second was sent


# ---- coming and going, and several at once


def test_projects_that_change_together_share_one_message_that_names_them_all(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path, names=("مشروع", "Bolt"))
    assert app.read(acme="INACTIVE", bolt="RESTORE_FAILED") == ["Agent Zaaheen: 2 backends changed"]
    said = app.outside.phone[-1][1].splitlines()
    assert said[0].startswith("مشروع: its backend is paused. Supabase: last fine 30 Dec 09:00 UTC")
    assert said[1].startswith("Bolt: its backend failed to start or pause.")
    assert said[2] == "To start it again, open it in the Supabase dashboard and choose Resume project."
    assert app.read(times=5) == []


def test_many_projects_are_all_named_in_as_few_messages_as_hold_them() -> None:
    change = BackendChange(Stand.PAUSED, Stand.FINE, START, START + FIVE, START + FIVE)
    due = [_Due(str(n), BackendNews(f"p{n}", f"{'م' * 70} {n}", supabase.VENDOR, change)) for n in range(40)]
    groups = _groups(due)
    assert [one for group in groups for one in group] == due
    assert 1 < len(groups) < 40
    for group in groups:
        _, said, _ = backends_message([one.news for one in group])
        assert len("\n".join(said).encode()) <= MAX_LINES_BYTES


def test_a_backend_that_comes_and_goes_for_hours_is_told_a_few_times_not_hundreds(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    told: list[str] = []
    for _ in range(60):  # twenty hours: ten minutes unhealthy, ten minutes healthy
        told += app.read(times=2, acme="ACTIVE_UNHEALTHY")
        told += app.read(times=2, acme="ACTIVE_HEALTHY")
    unhealthy = "Agent Zaaheen: Acme's backend is unhealthy"
    assert told == [unhealthy, BACK, unhealthy]
    hour = int(QUIET / FIVE)
    assert app.read(times=hour - 2) == []
    assert app.read(times=3) == [BACK]  # once it has held for an hour


def test_a_pause_after_much_coming_and_going_is_told_within_the_hour(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.read(times=2, acme="ACTIVE_UNHEALTHY")
    assert app.read(times=2, acme="ACTIVE_HEALTHY") == [BACK]
    assert app.read(acme="INACTIVE") == []
    assert app.read(times=int(QUIET / FIVE)) == [PAUSED]
    assert app.read(times=int(DAY / FIVE)) == []


def test_a_clock_set_back_delays_nothing_for_long(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.now += timedelta(hours=3)
    app.read(acme="ACTIVE_UNHEALTHY")
    app.now -= timedelta(hours=3)
    assert app.read(times=2) == ["Agent Zaaheen: Acme's backend is unhealthy"]
    app.outside.phone_down = True
    app.now += timedelta(hours=9)
    app.read(times=8, acme="INACTIVE")  # failed sends, the next try far ahead
    app.now -= timedelta(hours=9)
    app.outside.phone_down = False
    assert app.read(times=2) == [PAUSED]


@pytest.mark.parametrize("text", ["{", "[]", '{"backends": {"0123456789abcdef": 5}}'])
def test_a_broken_state_file_only_means_he_may_be_told_once_more(tmp_path: Path, text: str) -> None:
    (tmp_path / STATE_FILE).write_text(text, encoding="utf-8")
    app = App(Outside(acme="INACTIVE"), tmp_path)
    assert [title for title, _ in app.outside.phone] == [PAUSED]
    assert set(json.loads((tmp_path / STATE_FILE).read_text(encoding="utf-8"))) == {"backends"}


def test_the_next_briefing_says_it_and_the_one_after_does_not(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.read(acme="INACTIVE")
    app.start()  # also after a restart
    (line,) = app.backends.lines(START)
    assert line.startswith("Acme: its Supabase backend is paused (last fine 30 Dec 09:00 UTC")
    _, said = briefing((), day=date(2026, 12, 31), local_time="07:00", late=False, backends=[line])
    assert line in said
    assert app.backends.lines(app.now + timedelta(hours=1)) == ()


def test_a_backend_connected_on_the_page_is_watched_the_same(tmp_path: Path) -> None:
    now = START
    page = LivePortfolio(SamplePortfolio(START), names=lambda: {"bolt": "Bolt"}, clock=lambda: now)
    outside = Outside()
    watch = LaptopBackends(
        held=(_held_by(page), HeldReads("supabase", FIVE).of),
        directory=WorkspaceDirectory((ACME, BOLT)),
        clock=lambda: now,
        topic=TOPIC,
        transport=httpx.MockTransport(outside),
        state=tmp_path / STATE_FILE,
    )
    recipe = CardRecipe(card_id="supabase", title="Backend", source_label="Supabase")
    page.show("bolt", "supabase", recipe, health(ProjectState.PAUSED), read_at=now, schedule=FIVE)
    assert asyncio.run(watch.round()) == 1
    assert [title for title, _ in outside.phone] == ["Agent Zaaheen: Bolt's backend is paused"]
    page.hide("bolt", "supabase")
    assert watch.looks("bolt") == ()


# ---- the rules, and Monitoring's words, for any vendor


SURE = {ProjectState.PAUSED, ProjectState.FAILED, ProjectState.REMOVED}
OTHER = BackendVendor("otherbase", "Otherbase", "press Start in its console")


def health(state: ProjectState, at: datetime = START, *, broken: Sequence[str] = ()) -> BackendHealth:
    names = ("db", "auth") if state is not ProjectState.PAUSED else ()
    return BackendHealth(
        source="otherbase", project_ref="refrefref", state=state, fetched_at=at,
        services=tuple(ServiceHealth(name=n, healthy=n not in broken) for n in names),
    )  # fmt: skip


def step(kept: Mark, look: BackendLook, now: datetime = START) -> tuple[Mark, Stand | None]:
    mark, change = advance(look, kept, now)
    assert Mark.read(mark.text()) == mark  # it survives being kept
    assert len(mark.text()) <= 256  # a bookmark's limit
    return mark, None if change is None else change.stand


def test_the_same_read_looked_at_twice_never_confirms_itself() -> None:
    look = BackendLook(FIVE, health(ProjectState.HEALTHY, broken=["auth"]))
    mark, said = step(Mark(Stand.FINE, fine_at=START - FIVE), look)
    assert said is None
    assert step(mark, look, START + timedelta(minutes=1)) == (mark, None)
    again = BackendLook(FIVE, health(ProjectState.UNHEALTHY, START + FIVE))
    mark, said = step(mark, again, START + FIVE)
    assert said is Stand.UNHEALTHY
    assert (mark.fine_at, mark.bad_at) == (START - FIVE, START)  # since the first of the two reads


def state(now: ProjectState, at: datetime) -> BackendState:
    return BackendState(state=now, fetched_at=at)


def test_a_state_read_alone_tells_a_pause_but_only_a_full_read_says_all_is_well() -> None:
    at = START + timedelta(minutes=1)
    fine = Mark(Stand.FINE, fine_at=START)
    full = health(ProjectState.HEALTHY)
    assert step(fine, BackendLook(FIVE, full, state(ProjectState.PAUSED, at)), at)[1] is Stand.PAUSED
    # Readable enough to know it is paused, whatever else fails.
    failing = BackendLook(FIVE, full, state(ProjectState.PAUSED, at), failures=5, failing_since=START)
    assert step(fine, failing, at)[1] is Stand.PAUSED
    # Its state says healthy, but the rest could not be read: not known.
    unread = BackendLook(FIVE, full, state(ProjectState.HEALTHY, at), failures=2, failing_since=START)
    assert step(fine, unread, at)[1] is Stand.UNREAD
    # Healthy again since the last full read, which was of a paused one: the next full read says the rest.
    paused = Mark(Stand.PAUSED, fine_at=START - FIVE, bad_at=START)
    since = BackendLook(FIVE, health(ProjectState.PAUSED), state(ProjectState.HEALTHY, at))
    assert step(paused, since, at) == (paused, None)
    assert step(fine, BackendLook(FIVE, full, state(ProjectState.STARTING, at)), at) == (fine, None)
    # A service that is unhealthy is not confirmed by reading only the state again.
    broken = BackendLook(FIVE, health(ProjectState.HEALTHY, broken=["auth"]))
    mark, _ = step(fine, broken)
    again = BackendLook(FIVE, health(ProjectState.HEALTHY, broken=["auth"]), state(ProjectState.HEALTHY, at))
    assert step(mark, again, at)[1] is None


def test_a_page_connections_card_and_watch_take_in_its_state_between_full_reads() -> None:
    page = LivePortfolio(SamplePortfolio(START), names=lambda: {"bolt": "Bolt"}, clock=lambda: START)
    page.saw_state("bolt", "supabase", state(ProjectState.PAUSED, START))
    assert page.held("bolt", "supabase") is None  # never read in full: nothing to show yet
    recipe = CardRecipe(card_id="supabase", title="Backend", source_label="Supabase")
    page.show("bolt", "supabase", recipe, health(ProjectState.HEALTHY), read_at=START, schedule=FIVE)
    page.saw_state("bolt", "supabase", state(ProjectState.PAUSED, START + timedelta(minutes=1)))
    detail = page.project("bolt")
    assert detail is not None
    (card,) = [c for c in detail.cards if c.id == "supabase"]
    assert [e.text for e in card.entries] == ["The Supabase project is paused"]


def test_from_the_pause_to_the_phone_is_under_a_minute(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.now += timedelta(seconds=1)
    app.outside.status["acme"] = "INACTIVE"  # a second after a read: the longest wait there is
    paused_at, seconds = app.now, 0
    while not app.outside.phone:
        seconds += 1
        app.now = paused_at + timedelta(seconds=seconds)
        if (seconds + 1) % TICK.total_seconds() == 0:
            app.reread_now()
        if seconds % LOOK_EVERY_S == 0:
            asyncio.run(app.backends.round())
    assert seconds <= TICK.total_seconds() + LOOK_EVERY_S < 60


def test_reads_that_simply_stopped_are_unread_but_a_woken_machine_is_given_time() -> None:
    look = BackendLook(FIVE, health(ProjectState.HEALTHY))
    woken = START + timedelta(hours=8)
    mark, said = step(Mark(Stand.FINE, fine_at=START), look, woken)
    assert said is None
    assert step(mark, look, woken + FIVE)[1] is None
    assert step(mark, look, woken + timedelta(minutes=11))[1] is Stand.UNREAD


@pytest.mark.parametrize("kept", [None, "", "nonsense", "1|paused|x|-|-|-", "2|paused|-|-|-|-"])
def test_a_mark_that_cannot_be_read_starts_afresh(kept: str | None) -> None:
    assert Mark.read(kept) == Mark()


def note(look: BackendLook, seen: str | None, **more: UptimeReport | None) -> tuple[Note | None, str]:
    found = watch_backend("acme", "Acme", OTHER, look, uptime=more.get("uptime"), now=START, seen=seen)
    return found.note, found.state


def test_monitorings_finding_says_what_since_when_what_it_affects_and_what_to_do() -> None:
    fine = Mark(Stand.FINE, fine_at=START - FIVE).text()
    paused = BackendLook(FIVE, health(ProjectState.PAUSED))
    found, mark = note(paused, fine)
    assert found is not None
    assert (found.kind, found.severity) == (FindingKind.INCIDENT, Severity.P2)
    assert found.title == "Acme: the Otherbase backend is paused"
    assert "last read that was fine is from 30 Dec 08:55 UTC and the first that was not" in found.body
    assert "the exact time is not known" in found.body
    assert "no fresh check of the project's own addresses" in found.body
    assert "To start it again, press Start in its console. We can only read it" in found.body
    assert note(paused, mark) == (None, mark)  # written once
    once, mark = note(BackendLook(FIVE, health(ProjectState.HEALTHY)), mark)
    assert once is None  # one read can catch a blip
    back, _ = note(BackendLook(FIVE, health(ProjectState.HEALTHY, START + FIVE)), mark)
    assert back is not None
    assert (back.kind, back.title) == (FindingKind.INFO, "Acme: the Otherbase backend is healthy again")
    assert "Before that it was paused, first seen 30 Dec 09:00 UTC." in back.body


def test_the_finding_shows_the_projects_own_addresses_as_the_only_evidence_of_effect() -> None:
    site = SiteCheck(url="https://acme.example/", expect=Expect.OK, up=False, reason="uptime.no_answer",
                     checked_at=START)  # fmt: skip
    found, _ = note(
        BackendLook(FIVE, health(ProjectState.PAUSED)),
        None,
        uptime=UptimeReport(sites=(site,), fetched_at=START),
    )
    assert found is not None
    assert "Of the project's 1 watched addresses, 1 did not answer as they should" in found.body
    assert "It was already so at the first look" in found.body


def test_one_trouble_that_turns_into_another_says_what_it_was_before() -> None:
    seen = Mark(Stand.UNHEALTHY, fine_at=START - 3 * FIVE, bad_at=START - 2 * FIVE).text()
    found, _ = note(BackendLook(FIVE, health(ProjectState.PAUSED)), seen)
    assert found is not None
    assert "Since when: first read so at 30 Dec 09:00 UTC; before that it was unhealthy." in found.body


@pytest.mark.parametrize(
    ("now", "broken", "happened", "to_do"),
    [
        (
            ProjectState.FAILED,
            (),
            "the project failed to start, restore or pause.",
            "open the",
        ),
        (ProjectState.REMOVED, (), "Otherbase says the project has been removed.", "ask its support"),
        (ProjectState.HEALTHY, ("auth",), "says these services are unhealthy: auth.", "open the project"),
        (ProjectState.UNKNOWN, (), "says the project is in a state we do not know.", "open the project"),
    ],
)
def test_each_trouble_says_what_happened_and_what_the_owner_can_do(
    now: ProjectState, broken: tuple[str, ...], happened: str, to_do: str
) -> None:
    _, mark = note(BackendLook(FIVE, health(now, START - FIVE, broken=broken)), None)
    found, _ = note(BackendLook(FIVE, health(now, broken=broken)), mark if now not in SURE else None)
    assert found is not None
    assert happened in found.body
    assert to_do in found.body.partition("What to do:")[2]
    assert "does not show which parts of the product feel it" in found.body


def test_reads_that_stopped_with_no_error_point_to_the_log() -> None:
    old = health(ProjectState.HEALTHY, START - timedelta(hours=8))
    seen = Mark(Stand.FINE, fine_at=old.fetched_at, maybe=Stand.UNREAD, maybe_at=START - timedelta(hours=1))
    found, _ = note(BackendLook(FIVE, old), seen.text())
    assert found is not None
    assert "What to do: Check the dashboard's log." in found.body


def test_a_newer_state_stands_alone() -> None:
    full = HeldRead(FIVE).good(health(ProjectState.HEALTHY, broken=["auth"]))
    later = START + timedelta(minutes=1)
    unhealthy = full.saw(state(ProjectState.UNHEALTHY, later)).backend
    assert unhealthy is not None
    assert (unhealthy.state, unhealthy.fetched_at) == (ProjectState.UNHEALTHY, later)
    assert unhealthy.services == ()  # the older read's services are not shown as if they were as new
    paused = full.saw(state(ProjectState.PAUSED, later)).backend
    assert paused is not None
    assert (paused.state, paused.services) == (ProjectState.PAUSED, ())
    assert HeldRead(FIVE).saw(state(ProjectState.PAUSED, later)).backend is None


def test_an_unread_backend_is_a_risk_said_as_unknown() -> None:
    look = BackendLook(FIVE, None, failures=2, failing_since=START, code="source.auth")
    found, _ = note(look, None)
    assert found is not None
    assert (found.kind, found.title) == (FindingKind.RISK, "Acme: the Otherbase backend could not be read")
    assert "How it stands is unknown." in found.body
    assert "do not count it as paused or as fine" in found.body


def test_the_vendor_named_here_is_the_connectors_own() -> None:
    assert supabase.VENDOR.id == supabase.SOURCE
