"""A hosted backend that pauses or breaks reaches the owner once, for every project (30 Dec 2026).

Two made-up projects, ``acme`` and ``bolt``, each with its own Supabase project and token; the vendor and the
phone service are fake transports. No live API is ever called.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.live import LivePortfolio
from agentzaaheen.core.api.sample import SamplePortfolio
from agentzaaheen.core.api.summary import briefing
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.notify import Alert
from agentzaaheen.core.sdk import (
    BackendHealth,
    CardRecipe,
    Expect,
    FindingKind,
    ProjectState,
    ServiceHealth,
    Severity,
    SiteCheck,
    UptimeReport,
)
from agentzaaheen.core.sdk.backend_watch import BackendLook, BackendVendor, Mark, Stand, advance
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.plugins.agents.monitoring import Note, watch_backend
from agentzaaheen.plugins.connectors import supabase
from tools.dashboard import _held_by
from tools.dashboard_backends import STATE_FILE, TRIES, HeldReads, LaptopBackends
from tools.dashboard_reread import Reread
from tools.dashboard_supabase import SUPABASE_SCHEDULE, SupabaseProject, supabase_portfolio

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
            self.phone.append((request.headers["Title"], request.content.decode()))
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

    def __init__(self, outside: Outside, state: Path, now: datetime = START) -> None:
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
            directory=WorkspaceDirectory((ACME, BOLT)),
            clock=lambda: self.now,
            topic=TOPIC,
            transport=transport,
            may_send=lambda: self.live,
            on_alerts=self.told.extend,
            state=self.state / STATE_FILE,
        )
        asyncio.run(self.backends.round())

    def read(self, times: int = 1, **status: str | int) -> list[str]:
        """``times`` reads, 5 minutes apart, each looked at twice; the titles the phone got meanwhile."""
        self.outside.status |= status
        before = len(self.outside.phone)

        async def once() -> None:
            await self.reread.read()

        for _ in range(times):
            self.now += FIVE
            asyncio.run(once())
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
    assert app.read(acme="ACTIVE_HEALTHY") == [BACK]
    assert app.read(times=5) == []


def test_a_restart_while_paused_repeats_nothing_and_the_end_is_still_told(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    assert app.read(acme="INACTIVE") == [PAUSED]
    sent = len(app.outside.phone)
    for _ in range(3):
        app.now += timedelta(hours=7)
        app.start()
    assert app.read(times=3) == []
    assert len(app.outside.phone) == sent
    assert app.read(acme="ACTIVE_HEALTHY") == [BACK]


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
    assert app.read(acme="ACTIVE_HEALTHY") == [BACK]
    assert app.read(times=2, acme="A_NEW_WORD") == ["Agent Zaaheen: Acme's backend is in an unknown state"]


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


def test_an_alert_that_could_not_be_sent_is_tried_again_and_given_up_after_a_while(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.outside.phone_down = True
    assert app.read(acme="INACTIVE") == []
    assert app.told == []
    app.outside.phone_down = False
    asyncio.run(app.backends.round())
    assert [title for title, _ in app.outside.phone] == [PAUSED]
    app.outside.phone_down = True
    app.read(times=TRIES, acme="ACTIVE_HEALTHY")
    assert [a.title for a in app.told] == [PAUSED, BACK]  # counted and kept in the timeline all the same


def test_in_standby_nothing_goes_to_the_phone(tmp_path: Path) -> None:
    app = App(Outside(), tmp_path)
    app.live = False
    assert app.read(acme="INACTIVE") == []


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
    lines = app.backends.lines(START)
    assert len(lines) == 1
    assert lines[0].startswith("Acme: its Supabase backend is paused (last fine 30 Dec 09:00 UTC")
    _, said = briefing((), day=date(2026, 12, 31), local_time="07:00", late=False, backends=lines)
    assert lines[0] in said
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
    back, _ = note(BackendLook(FIVE, health(ProjectState.HEALTHY)), mark)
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


def test_an_unread_backend_is_a_risk_said_as_unknown() -> None:
    look = BackendLook(FIVE, None, failures=2, failing_since=START, code="source.auth")
    found, _ = note(look, None)
    assert found is not None
    assert (found.kind, found.title) == (FindingKind.RISK, "Acme: the Otherbase backend could not be read")
    assert "How it stands is unknown." in found.body
    assert "do not count it as paused or as fine" in found.body


def test_the_vendor_named_here_is_the_connectors_own() -> None:
    assert supabase.VENDOR.id == supabase.SOURCE
