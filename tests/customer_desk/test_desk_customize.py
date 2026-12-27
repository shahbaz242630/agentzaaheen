"""The demo's shell: Customize filled with a made-up set-up, no way to give it a key, and an honest page."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest

from desk import abilities
from desk.guard import HEADERS as DOOR_HEADERS
from desk.portal import customize
from desk.portal.samples import LIVE, SAMPLES
from tests.customer_desk.live_page import idle
from tests.customer_desk.test_desk_apart import APP, ROOT, imports
from tests.customer_desk.world import SITE, Visitor, running

READS = (
    "registry", "settings", "settings/site", "models", "roles", "connections", "connections/import",
    "members", "claude-key", "openai-key", "server-token", "model-key", "passkey", "passkeys", "mcp",
    "plugins/custom",
    "plugins/custom/gulf-customer-care", "model-hosts", "name-check", "alert-keys", "service-keys",
    "assignments", "workspaces", *(f"workspaces/{slug}" for slug in (LIVE, *SAMPLES)),
)  # fmt: skip
KEY = re.compile(
    r"sk-ant-|(?:sk|rk)_(?:live|test)_|gh[pousr]_\w|github_pat_|AKIA[A-Z0-9]{8}|-----BEGIN|xox[bp]-|eyJ[\w-]{20}"
)
VALUES = {
    "time_zone": "Asia/Riyadh", "briefing_gather_time": "06:00", "briefing_send_time": "08:00",
    "weekly_meeting_day": "sunday", "owner_display_name": "  Nadia ", "product_name": "Agent Zaaheen",
}  # fmt: skip
PLANTED = "sk-ant-planted-by-a-stranger"


def refused(answer: httpx.Response) -> tuple[int, str]:
    return answer.status_code, answer.json()["detail"]


def agree(me: Visitor, path: str, body: dict[str, Any], ask: str | None = None) -> httpx.Response:
    """Do a step that asks for the owner's yes, as the page does it."""
    assert refused(me.post(path, body)) == (403, "yes.needs_passkey")
    options = me.post(ask or f"{path}/options", body).json()["options"]
    assert options["says"]
    return me.post(path, {**body, "credential": {"demo": True, "challenge": options["challenge"]}})


def test_no_answer_holds_a_key_or_a_real_address() -> None:
    with running() as world:
        me = world.visitor(others=True)
        for path in READS:
            answer = me.http.get(f"/api/{path}")
            assert answer.status_code == 200, path
            assert not KEY.search(answer.text), path
            for host in re.findall(r"https?://([^/\"\\]+)", answer.text):
                assert host.endswith((".example", ".example.com")) or f"https://{host}" == SITE, (path, host)
        assert {
            a.status_code for a in (world.visitor(signed_in=False).http.get(f"/api/{p}") for p in READS)
        } == {401}


def test_the_set_up_is_filled_for_every_business() -> None:
    with running() as world:
        me = world.visitor(others=True)
        names = {one["id"]: one["name"] for one in me.get("workspaces")}
        projects = me.get("connections")["projects"]
        assert {one["slug"]: one["name"] for one in projects} == names
        assert all([s for s in one["services"] if s["status"] == "live"] for one in projects)
        used = {use["project_id"] for item in me.get("registry")["connectors"] for use in item["uses"]}
        assert used == set(names)
        assert all((one["sample"], one["live"]) == (False, True) for one in me.get("workspaces"))
        defaults = [one for one in me.get("models")["models"] if one["default"]]
        assert [one["where"] for one in defaults] == ["local"]  # what the page insists on
        assert "ago:" not in json.dumps([me.get(path) for path in READS])


@pytest.mark.parametrize(
    "path",
    [
        "claude-key", "claude-key/options", "openai-key", "server-token", "model-key", "service-keys/exa",
        "alert-keys/ntfy", "mcp", "mcp/parcel-tracker/key", "model-hosts", "model-hosts/test",
        "settings/site", "connections/palm-grove/stripe", "connections/palm-grove/stripe/options",
        "plugins/custom", "members/invites", "passkeys/add", "passkey/enrol", "name-check/remove",
        "standby/live",
    ],
)  # fmt: skip
def test_nothing_takes_a_key(path: str, capsys: pytest.CaptureFixture[str]) -> None:
    with running() as world:
        me = world.visitor()
        for body in ({"key": PLANTED}, {"client_secret": PLANTED, "credential": {"challenge": "x"}}):
            answer = me.post(path, body)
            assert refused(answer) == (409, customize.NOT_HERE)
        with world.store.tx() as tx:
            kept = [tuple(row) for row in tx.all("SELECT * FROM portal")]
        assert PLANTED not in str(kept)
        assert (
            me.http.post(f"/api/{path}", json={}, headers={"Origin": "https://evil.test"}).status_code == 403
        )
    told = capsys.readouterr()
    assert PLANTED not in told.out + told.err


def test_settings_are_saved_after_a_yes_and_only_on_ones_own_desk() -> None:
    with running() as world:
        me, other = world.visitor(), world.visitor()
        before = other.get("settings")
        saved = agree(me, "settings", VALUES).json()
        assert (saved["owner_display_name"], saved["time_zone"]) == ("Nadia", "Asia/Riyadh")
        assert saved["changed_at"] is not None
        assert me.get("settings") == saved
        assert other.get("settings") == before
        me.post("desk/reset")
        assert me.get("settings") == before


def test_a_yes_is_for_exactly_those_settings_and_works_once() -> None:
    with running() as world:
        me = world.visitor()
        options = me.post("settings/options", VALUES).json()["options"]
        signed = {"credential": {"demo": True, "challenge": options["challenge"]}}
        other = {**VALUES, "owner_display_name": "Somebody"}
        assert refused(me.post("settings", {**other, **signed})) == (403, "yes.refused")
        assert me.post("settings", {**VALUES, **signed}).status_code == 200
        assert refused(me.post("settings", {**VALUES, **signed})) == (403, "yes.refused")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"time_zone": "Moon/Base"}, "settings.bad_zone"),
        ({"time_zone": "../etc/passwd"}, "settings.bad_zone"),
        ({"briefing_send_time": "05:00"}, "settings.bad_order"),
        ({"owner_display_name": "\u200b"}, "settings.bad_name"),
        ({"product_name": "x" * 41}, "request.invalid"),
        ({"key": PLANTED}, "request.invalid"),
    ],
)
def test_wrong_settings_are_refused(change: dict[str, str], code: str) -> None:
    with running() as world:
        assert refused(world.visitor().post("settings/options", {**VALUES, **change})) == (422, code)


def test_switching_off_is_one_click_and_on_needs_a_yes() -> None:
    skill = {"kind": "skill", "id": "read-logs"}
    with running() as world:
        me = world.visitor()

        def state() -> str:
            return str({one["id"]: one["state"] for one in me.get("registry")["skills"]}["read-logs"])

        assert refused(me.post("registry/requests", skill)) == (409, "registry.not_off")
        assert me.post("registry/switch-off", skill).status_code == 200
        assert state() == "off"
        assert refused(me.post("registry/switch-off", skill)) == (409, "registry.not_on")
        request = me.post("registry/requests", skill).json()["requests"][0]["id"]
        assert refused(me.post("registry/requests", skill)) == (409, "registry.already_asked")
        assert me.post(f"registry/requests/{request}/withdraw", {}).json()["requests"] == []
        request = me.post("registry/requests", skill).json()["requests"][0]["id"]
        path = f"registry/requests/{request}/approve"
        assert refused(me.post(path, {})) == (403, "yes.needs_passkey")
        challenge = me.post(f"{path}/options", {}).json()["options"]["challenge"]
        done = me.post(path, {"credential": {"challenge": challenge}}).json()
        assert (done["requests"], state()) == ([], "on")
        assert refused(me.post(path, {})) == (404, "registry.unknown_request")
        nobody = {"kind": "connector", "id": "nobody"}
        assert refused(me.post("registry/switch-off", nobody)) == (404, "registry.unknown_item")


def test_the_board_may_do_less_at_once_and_more_after_a_yes() -> None:
    path = "workspaces/trailmate/board-approvals"
    with running() as world:
        me = world.visitor(others=True)
        assert me.post(f"{path}/read", {}).json()["on"] is True
        assert (
            me.post(path, {"on": False, "daily_cap": 5, "kinds": {"chain_result": False}}).status_code == 200
        )
        for change in ({"on": True}, {"daily_cap": 6}, {"kinds": {"chain_result": True}}):
            assert agree(me, path, change).status_code == 200
        now = me.post(f"{path}/read", {}).json()
        assert (now["on"], now["daily_cap"], [kind["on"] for kind in now["kinds"]]) == (True, 6, [True, True])
        for wrong in ({}, {"daily_cap": 201}, {"kinds": {"payments": True}}, {"daily_cap": True}):
            assert me.post(path, wrong).status_code == 422
        assert refused(me.post("workspaces/nobody/board-approvals/read", {})) == (404, "workspace.unknown")
        live = me.post(f"workspaces/{LIVE}/board-approvals/read", {}).json()["week"]
        assert (live["by_board"], live["share_without_person"]) == (
            0,
            None,
        )  # no made-up work where work is real


# ---- what works today


def test_what_works_is_said_with_the_exact_words_and_can_be_pressed() -> None:
    unknown = {"detail": "request.unknown"}
    with running(first_page=False) as world:
        me = world.visitor()
        shown = me.get("platform")
        assert [label["name"] for label in shown["labels"]] == [
            "Already working",
            "In progress",
            "Coming next",
        ]
        by_label = {
            label: {a["id"] for a in shown["abilities"] if a["label"] == label}
            for label, _ in abilities.LABELS
        }
        assert by_label["being_built"] == {
            "gmail", "outlook", "github", "supabase", "stripe", "paddle", "revenuecat", "uptime",
            "health_checks", "code_review", "private_models",
        }  # fmt: skip
        assert by_label["planned"] == {"writing_code", "clouds", "social", "tenders", "live_pricing"}
        for one in abilities.ABILITIES:
            assert bool(one.routes) == (one.label == "works_now"), one.id
            for method, path in one.routes:
                answer = me.http.get(path) if method == "GET" else me.http.post(path, json={})
                idle(me)
                assert answer.json() != unknown if answer.status_code == 404 else answer.status_code != 405, (
                    path
                )


# ---- the page


def test_the_demo_never_imports_the_platforms_server_or_its_secrets() -> None:
    never = re.compile(r"agentzaaheen\.core\.(?:api|db|database|vault|store)\b")
    for file in (APP / "desk").rglob("*.py"):
        assert not never.search(file.read_text(encoding="utf-8")), file
        assert not imports(file) & {"tests", "tools"}, file


def test_every_box_for_a_key_in_the_dashboard_is_closed_here() -> None:
    build = (APP / "ui" / "build.mjs").read_text(encoding="utf-8")
    source = ROOT / "apps" / "dashboard" / "src"
    boxes = [
        f
        for f in source.rglob("*.tsx")
        if ".test." not in f.name and 'type="password"' in f.read_text("utf-8")
    ]
    assert len(boxes) > 5
    for file in boxes:
        assert f'"{file.relative_to(source).as_posix()}": "' in build, file
    ours = [f.name for f in (APP / "ui" / "src").glob("*.tsx") if 'type="password"' in f.read_text("utf-8")]
    assert ours == ["SignInScreen.tsx"]


def check_page(html: str) -> None:
    """Nothing inline and nothing from outside, so our content security policy lets all of it through."""
    assert not re.search(r"<style|\sstyle=|\son\w+=", html)
    assert all(re.search(r'\ssrc="/', tag) for tag in re.findall(r"<script[^>]*>", html))
    assert not re.search(r"<script[^>]*>[^<]", html)
    assert all(link.startswith("/") for link in re.findall(r'(?:src|href)="([^"]*)"', html))


def test_the_page_fits_the_content_security_policy() -> None:
    check_page((APP / "ui" / "index.html").read_text(encoding="utf-8"))
    policy = DOOR_HEADERS["Content-Security-Policy"]
    for kind in ("default-src", "script-src", "style-src", "img-src", "font-src", "connect-src"):
        assert f"{kind} 'self'" in policy
    built = APP / "web-dist"
    if not built.is_dir():
        pytest.skip("the page is not built here; ui/build.mjs checks its own output")
    check_page((built / "index.html").read_text(encoding="utf-8"))
    for sheet in built.rglob("*.css"):
        assert not re.search(r"url\(\s*[\"']?(?:https?:|//|data:)", sheet.read_text(encoding="utf-8")), sheet


def test_the_built_page_is_served_with_its_files() -> None:
    built = APP / "web-dist"
    if not built.is_dir():
        pytest.skip("the page is not built here")
    with running(web=built) as world:
        me = world.visitor(signed_in=False)
        page = me.http.get("/")
        assert page.status_code == 200
        for link in re.findall(r'(?:src|href)="([^"]*)"', page.text):
            assert me.http.get(link).status_code == 200, link


def test_the_guide_leads_to_places_and_calls_the_real_page_has() -> None:
    steps = (APP / "ui" / "src" / "guideSteps.ts").read_text(encoding="utf-8")
    source = ROOT / "apps" / "dashboard" / "src"
    labels = (source / "components" / "WorkspaceView.tsx").read_text(encoding="utf-8")
    tabs = re.findall(r'tab: "([^"]+)"', steps)
    assert tabs
    assert all(f'"{tab}"' in labels for tab in tabs)
    with running() as world:
        names = {one["id"]: one["name"] for one in world.visitor().get("workspaces")}
    assert f'LIVE = "{names[LIVE]}"' in steps
    assert f"/api/workspaces/{LIVE}/" in steps
    calls = (source / "api.ts").read_text(encoding="utf-8")
    for word in ("/ask`", "/run`", "/approve`", "/accept`", '"/api/chat"'):
        assert word in calls, word
    assert not re.search(r"\b(?:night|morning|sleep|small shop)\b", steps, re.IGNORECASE)


def test_home_says_agents_work_only_where_they_do() -> None:
    home = (APP / "ui" / "src" / "HomeView.tsx").read_text(encoding="utf-8")
    line = next(one for one in home.splitlines() if one.startswith("const WORKS"))
    pairs = re.findall(r"(\w+): \[([^\]]*)\]", line)
    works = {area: set(re.findall(r'"(\w+)"', agents)) for area, agents in pairs}
    assert set(works) == {pillar.id for pillar in abilities.PILLARS if pillar.turns_on is not None}
    # The report's agent looks at all of them, so it stands at none.
    assert set().union(*works.values()) == set(abilities.WORKING_AREAS) - {"analytics"}
    assert '"Sample numbers"' in home


def test_the_guides_first_step_finds_the_button_on_home() -> None:
    source = APP / "ui" / "src"
    steps = (source / "guideSteps.ts").read_text(encoding="utf-8")
    strip = (source / "RoundStrip.tsx").read_text(encoding="utf-8")
    home = (source / "HomeView.tsx").read_text(encoding="utf-8")
    assert 'button[data-demo="run"]' in steps
    assert 'mark="run"' in strip
    assert "data-demo={mark}" in strip
    assert all('aria-label="Your team\'s round"' in one for one in (strip, home))


def test_no_page_offers_to_skip_the_set_up() -> None:
    for file in (APP / "ui").rglob("*.*"):
        if file.suffix in {".ts", ".tsx", ".css", ".html"} and "node_modules" not in file.parts:
            assert not re.search(r"\bskip", file.read_text(encoding="utf-8"), re.IGNORECASE), file


def test_nobody_is_asked_for_windows_hello() -> None:
    build = (APP / "ui" / "build.mjs").read_text(encoding="utf-8")
    assert "NOT_SAID" in build[build.index("const NEVER") : build.index("function checkBuilt")]
    built = APP / "web-dist"
    if not built.is_dir():
        pytest.skip("the page is not built here; ui/build.mjs checks its own output")
    for script in built.rglob("*.js"):
        named = re.findall(r".{0,26}Windows\s+Hello", script.read_text(encoding="utf-8"))
        assert all(place.endswith("with a passkey, such as Windows Hello") for place in named), named
