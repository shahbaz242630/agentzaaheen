"""Customize: connectors, skills, plugins, MCP, keys, settings, members and Board approvals.

The set-up shown is made up (``data/customize.json``). What is harmless works on the caller's own desk: the
settings, the switches, and what the Board may decide. Everybody uses the same login, so nothing here takes a
key, a token or a password: every step that would is answered with :data:`NOT_HERE`, its body unread, and the
page has no box for one (``ui/build.mjs``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self
from uuid import uuid4
from zoneinfo import available_timezones

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from desk.portal import state, yes
from desk.portal.data import customize, empty, registry
from desk.portal.live import connected, notes
from desk.portal.samples import LIVE, SAMPLES, shown_on, story_of, views
from desk.portal.samples.shapes import ago
from desk.sessions import COOKIE
from desk.store import Tx
from desk.words import cleaned
from desk.world import Mine, W, World, end_desk

type Json = dict[str, Any]

NOT_HERE = "demo.not_here"  # the page says it in words (``ui/src/demoWords.ts``)
AREAS = (
    "alert-keys", "assignments", "claude-key", "connections", "invites", "mcp", "members", "model-hosts",
    "model-jobs", "model-key", "name-check", "oauth", "openai-key", "passkey", "passkeys", "plugins",
    "server-token", "service-keys", "standby",
)  # fmt: skip
SETTINGS, SWITCHES, BOARD = "customize.settings", "customize.switches", "customize.board"
KINDS = ("chain_result", "agent_result")  # what the Board can decide
MOST_A_DAY = 200


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SettingsBody(_Body):
    """The tenant's own settings, all of them."""

    time_zone: str = Field(min_length=1, max_length=64)
    briefing_gather_time: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    briefing_send_time: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    weekly_meeting_day: Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    owner_display_name: str = Field(min_length=1, max_length=60)
    product_name: str = Field(min_length=1, max_length=40)


class SignedSettings(SettingsBody):
    """The settings with the owner's yes."""

    credential: Json | None = None


class SwitchBody(_Body):
    """One connector or skill."""

    kind: Literal["connector", "skill"]
    id: str = Field(max_length=64)


class NothingBody(_Body):
    """No wish beyond the address."""


class YesBody(_Body):
    """The owner's yes alone."""

    credential: Json | None = None


class BoardBody(_Body):
    """What changes about the Board's own decisions; what is left out stays."""

    on: bool | None = None
    daily_cap: Annotated[int, Field(ge=0, le=MOST_A_DAY, strict=True)] | None = None
    kinds: dict[Literal["chain_result", "agent_result"], bool] | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.on is None and self.daily_cap is None and not self.kinds:
            raise ValueError("nothing to change")
        return self


class SignedBoard(BoardBody):
    """The change with the owner's yes."""

    credential: Json | None = None


def register(app: FastAPI) -> None:
    """The routes of Customize, and signing out."""

    @app.post("/api/session/sign-out")
    async def sign_out(mine: Mine, response: Response, world: W) -> dict[str, bool]:
        await end_desk(world, mine)
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return {"required": True, "signed_in": False}

    _settings_routes(app)
    _switch_routes(app)
    _board_routes(app)
    _read_routes(app)
    _not_here(app)  # last: only what nobody else answers


# ---- the settings


def settings_of(tx: Tx, desk_id: str) -> Json:
    """The settings as this desk has them."""
    return {**empty("settings"), "switches": True, **(state.read(tx, desk_id, SETTINGS) or {})}


def _valid(body: SettingsBody) -> Json:
    """The values to keep, or the page's own code for what is wrong."""
    values = body.model_dump(exclude={"credential"})
    for name in ("owner_display_name", "product_name"):
        values[name] = " ".join(cleaned(values[name]).split())
        if not values[name]:
            raise HTTPException(422, "settings.bad_name")
    if values["time_zone"] not in available_timezones():
        raise HTTPException(422, "settings.bad_zone")
    if values["briefing_gather_time"] >= values["briefing_send_time"]:
        raise HTTPException(422, "settings.bad_order")
    return values


def _settings_routes(app: FastAPI) -> None:
    @app.get("/api/settings")
    async def read(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return settings_of(tx, mine)

    @app.post("/api/settings/options")
    async def ask(body: SettingsBody, mine: Mine, world: W) -> Json:
        values = _valid(body)
        with world.store.tx() as tx:
            says = "Save the settings of your demo."
            return {"options": yes.ask(tx, mine, world.clock(), action=SETTINGS, about=values, says=says)}

    @app.post("/api/settings")
    async def save(body: SignedSettings, mine: Mine, world: W) -> Json:
        values, now = _valid(body), world.clock()
        with world.store.tx() as tx:
            yes.check(tx, mine, now, action=SETTINGS, about=values, credential=body.credential)
            state.keep(tx, mine, SETTINGS, {**values, "changed_at": now.isoformat()})
            return settings_of(tx, mine)


# ---- the businesses in the made-up set-up


def _told(tx: Tx, desk_id: str, now: datetime) -> Json:
    """The made-up set-up as this desk has it: only the businesses it shows, in every list and count.

    The live business has what its owner connected.
    """
    told: Json = customize(now)
    shown, reads = {LIVE, *shown_on(tx, desk_id)}, told["reads"]
    told["connections"] = [
        {**one, "uses": connected.uses(tx, desk_id, now)} if one["slug"] == LIVE else one
        for one in told["connections"]
        if one["slug"] in shown
    ]
    members, names = reads["members"], reads["name-check"]
    members["workspaces"] = [one for one in members["workspaces"] if one["slug"] in shown]
    members["invites"] = [one for one in members["invites"] if one["workspace"] in shown]
    people = []
    for person in members["people"]:
        roles = [role for role in person["roles"] if role["workspace"] in {None, *shown}]
        if roles or not person["roles"]:  # who only works for the others is not named either
            people.append({**person, "roles": roles})
    members["people"] = people
    names["projects"] = [one for one in names["projects"] if one["slug"] in shown]
    if (paid := connected.payments(tx, desk_id)) is not None:
        for one in names["projects"]:
            if one["slug"] == LIVE:
                one["sources"] = [{
                    "source": paid[0], "label": paid[1], "ok": True, "outcome": "names.read",
                    "said": f"Read {one['prints']} names.", "names": one["prints"], "new": 0,
                }]  # fmt: skip
    names["codes"] = sum(one["prints"] for one in names["projects"])
    return told


# ---- the switches


def _registry(tx: Tx, desk_id: str, now: datetime) -> Json:
    """Connectors, skills and plugins: who uses each, and how this desk switched them."""
    page: Json = registry()
    for project in _told(tx, desk_id, now)["connections"]:
        used = {*project["also"], *(one["connector"] for one in project["uses"])}
        for item in page["connectors"]:
            if item["id"] in used:
                item["uses"].append({"project_id": project["slug"], "status": "live"})
                if project["slug"] == LIVE:  # its Tech stack shows no more than the name
                    item["name"] = f"{item['name']} (sample)"
    changed = state.read(tx, desk_id, SWITCHES) or {"states": {}, "requests": []}
    for kind in ("connector", "skill"):
        for item in page[f"{kind}s"]:
            item["state"] = changed["states"].get(f"{kind}:{item['id']}", item["state"])
            if kind == "connector" and item["state"] != "on":
                item["uses"] = []  # switched off, so no page may call it connected
    page["requests"] = changed["requests"]
    return page


def _item(page: Json, wish: SwitchBody) -> Json:
    for item in page[f"{wish.kind}s"]:
        if item["id"] == wish.id:
            found: Json = item
            return found
    raise HTTPException(404, "registry.unknown_item")


def _request(page: Json, request_id: str) -> Json:
    for one in page["requests"]:
        if one["id"] == request_id:
            found: Json = one
            return found
    raise HTTPException(404, "registry.unknown_request")


def _keep(tx: Tx, desk_id: str, page: Json) -> None:
    states = {
        f"{kind}:{one['id']}": one["state"] for kind in ("connector", "skill") for one in page[f"{kind}s"]
    }
    state.keep(tx, desk_id, SWITCHES, {"states": states, "requests": page["requests"]})


def _switch_routes(app: FastAPI) -> None:
    @app.get("/api/registry")
    async def items(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return _registry(tx, mine, world.clock())

    @app.post("/api/registry/switch-off")
    async def off(body: SwitchBody, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            page = _registry(tx, mine, world.clock())
            item = _item(page, body)
            if item["state"] != "on":
                raise HTTPException(409, "registry.not_on")
            item["state"] = "off"
            _keep(tx, mine, page)
            return _registry(tx, mine, world.clock())

    @app.post("/api/registry/requests")
    async def ask_for(body: SwitchBody, mine: Mine, world: W) -> Json:
        now = world.clock()
        with world.store.tx() as tx:
            page = _registry(tx, mine, now)
            if _item(page, body)["state"] == "on":
                raise HTTPException(409, "registry.not_off")
            if any((one["kind"], one["item_id"]) == (body.kind, body.id) for one in page["requests"]):
                raise HTTPException(409, "registry.already_asked")
            page["requests"].append({
                "id": str(uuid4()), "kind": body.kind, "item_id": body.id,
                "requested_at": now.isoformat(), "stale": False,
            })  # fmt: skip
            _keep(tx, mine, page)
            return page

    async def dropped(request_id: str, body: NothingBody, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            page = _registry(tx, mine, world.clock())
            page["requests"].remove(_request(page, request_id))
            _keep(tx, mine, page)
            return page

    for word in ("withdraw", "refuse"):
        app.post(f"/api/registry/requests/{{request_id}}/{word}", name=word)(dropped)

    @app.post("/api/registry/requests/{request_id}/approve/options")
    async def ask(request_id: str, body: NothingBody, mine: Mine, world: W) -> Json:
        del body
        now = world.clock()
        with world.store.tx() as tx:
            page = _registry(tx, mine, now)
            one = _request(page, request_id)
            item = _item(page, SwitchBody(kind=one["kind"], id=one["item_id"]))
            says = f"Switch on {item.get('name') or item['title']}."
            return {"options": yes.ask(tx, mine, now, action=SWITCHES, about=request_id, says=says)}

    @app.post("/api/registry/requests/{request_id}/approve")
    async def approve(request_id: str, body: YesBody, mine: Mine, world: W) -> Json:
        now = world.clock()
        with world.store.tx() as tx:
            page = _registry(tx, mine, now)
            one = _request(page, request_id)
            yes.check(tx, mine, now, action=SWITCHES, about=request_id, credential=body.credential)
            _item(page, SwitchBody(kind=one["kind"], id=one["item_id"]))["state"] = "on"
            page["requests"].remove(one)
            _keep(tx, mine, page)
            return _registry(tx, mine, now)


# ---- what the Board may decide by itself


def board_rules(tx: Tx, desk_id: str, slug: str) -> Json:
    """What the Board may decide for this business: ``on``, ``daily_cap``, ``kinds``, ``changed_at``."""
    start = {"on": True, "daily_cap": 20, "kinds": dict.fromkeys(KINDS, True), "changed_at": None}
    return {**start, **(state.read(tx, desk_id, BOARD) or {}).get(slug, {})}


def _board(tx: Tx, desk_id: str, slug: str, now: datetime) -> Json:
    rules = board_rules(tx, desk_id, slug)
    # The live business has its own, real counts; the samples' are made up.
    told = (
        views.board_week(story_of(tx, desk_id, slug, now))
        if slug in SAMPLES
        else notes.week(tx, desk_id, now)
    )
    return {
        **rules,
        "kinds": [{"kind": kind, "on": rules["kinds"][kind]} for kind in KINDS],
        "accepted_today": told.get("today", 0),
        "claude_key": True,
        "may_switch_on": True, "may_switch_off": True, "may_raise_cap": True, "may_lower_cap": True,
        "may_put_kind_back": True, "may_take_kind_off": True,
        "week": told.get("week") or {
            "since": now.date().isoformat(), "by_board": 0, "by_people": 0, "waiting": 0,
            "share_without_person": None, "email_replies_by_people": 0,
        },
    }  # fmt: skip


def _known(slug: str) -> str:
    if slug != LIVE and slug not in SAMPLES:
        raise HTTPException(404, "workspace.unknown")
    return slug


def _lets_it_do_more(rules: Json, change: BoardBody) -> bool:
    return (
        (change.on is True and not rules["on"])
        or (change.daily_cap is not None and change.daily_cap > rules["daily_cap"])
        or any(on and not rules["kinds"][kind] for kind, on in (change.kinds or {}).items())
    )


def _board_routes(app: FastAPI) -> None:
    path = "/api/workspaces/{slug}/board-approvals"

    @app.post(f"{path}/read")
    async def read(slug: str, body: NothingBody, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return _board(tx, mine, _known(slug), world.clock())

    @app.post(f"{path}/options")
    async def ask(slug: str, body: BoardBody, mine: Mine, world: W) -> Json:
        about = [_known(slug), body.model_dump()]
        says = "Let the Board decide more by itself for this business."
        with world.store.tx() as tx:
            return {"options": yes.ask(tx, mine, world.clock(), action=BOARD, about=about, says=says)}

    @app.post(path)
    async def save(slug: str, body: SignedBoard, mine: Mine, world: W) -> Json:
        about = [_known(slug), body.model_dump(exclude={"credential"})]
        now = world.clock()
        with world.store.tx() as tx:
            rules = board_rules(tx, mine, slug)
            if _lets_it_do_more(rules, body):  # less is one click, more is the owner's yes
                yes.check(tx, mine, now, action=BOARD, about=about, credential=body.credential)
            rules["kinds"].update(body.kinds or {})
            if body.on is not None:
                rules["on"] = body.on
            if body.daily_cap is not None:
                rules["daily_cap"] = body.daily_cap
            rules["changed_at"] = now.isoformat()
            state.keep(tx, mine, BOARD, {**(state.read(tx, mine, BOARD) or {}), slug: rules})
            return _board(tx, mine, slug, now)


# ---- what is only shown


def _connections(tx: Tx, desk_id: str, now: datetime) -> Json:
    """Every business with the services it uses, and those it could add."""
    told, about = _told(tx, desk_id, now), {one["id"]: one for one in registry()["connectors"]}
    recent, start = ago(now, minutes=4), ago(now, days=40)

    def service(name: str, use: Json | None) -> Json:
        proof = told["services"][name]
        shown = {
            "connector": name, "display_name": about[name]["name"], "category": about[name]["category"],
            "description": about[name]["description"], "status": "not_connected" if use is None else "live",
            "connected_at": None, "rotated_at": None, "status_at": None, "last_read_at": None,
            "last_read_code": None, "last_probe_at": None, "last_probe_codes": [], "key_expires_at": None,
            "settings": {}, "write_proof": proof, "needs_key": proof not in {"none", "scopes"},
            "provider": {"gmail": "google", "outlook": "microsoft"}.get(name),
        }  # fmt: skip
        if use is not None:
            shown |= {"connected_at": start, "status_at": start, "last_read_at": recent}
            shown |= {"settings": use.get("settings", {}), "key_expires_at": use.get("key_ends")}
            if "address" in use:
                shown["mailbox"] = {
                    "address": use["address"], "read_today": use["read"], "classes": use["classes"],
                    "last_poll_at": recent, "last_poll_code": None, "needs_reconnecting": False,
                    "sender": None,
                }  # fmt: skip
        return shown

    projects = []
    for one in told["connections"]:
        uses = {use["connector"]: use for use in one["uses"]}
        services = [service(name, uses.get(name)) for name in told["services"]]
        projects.append({"slug": one["slug"], "name": one["name"], "services": services})
    return {"available": True, "projects": projects}


def _models(world: World) -> Json:
    """The AIs the chat offers. The page wants exactly one default, and that one on an own server."""
    models = []
    for one in world.chat.choices:
        local = one.id == "private" or (one.id == "claude" and world.fake_model)
        models.append({
            "id": one.id, "label": one.name, "where": "local" if local else "cloud",
            "available": one.model is not None, "default": False, "note": one.note or "",
            "provider": None, "needs_key": False, "needs_notice": False,
        })  # fmt: skip
    able = [one for one in models if one["where"] == "local"]
    next((one for one in able if one["available"]), able[0])["default"] = True
    return {"models": models}


def _read_routes(app: FastAPI) -> None:
    def shown(name: str) -> None:
        @app.get(f"/api/{name}", name=name)
        async def read(mine: Mine, world: W) -> Json:
            with world.store.tx() as tx:
                told: Json = _told(tx, mine, world.clock())["reads"][name]
            return told

    for name in customize(datetime.now(UTC))["reads"]:
        shown(name)

    @app.get("/api/connections")
    async def connections(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return _connections(tx, mine, world.clock())

    @app.get("/api/models")
    async def models(mine: Mine, world: W) -> Json:
        del mine
        return _models(world)

    @app.get("/api/roles")
    async def roles(mine: Mine) -> Any:  # noqa: ANN401  # JSON
        del mine
        return empty("roles")

    @app.get("/api/settings/site")
    async def site(mine: Mine, world: W) -> Json:
        del mine
        return {"switches": True, "address": None, "opened_at": world.settings.site, "changed_at": None}

    @app.get("/api/passkeys")
    async def passkeys(mine: Mine, world: W) -> Json:
        del mine
        now = world.clock()
        site_name = world.settings.site.partition("://")[2].partition(":")[0]
        kept = [
            ("demo-laptop", "Office laptop", 41, 1),
            ("demo-phone", "My phone", 40, 9),
        ]
        return {
            "switches": True, "add_a_second": False, "most": 10,
            "passkeys": [
                {"ref": ref, "name": name, "here": True, "site": site_name,
                 "added_at": ago(now, days=added), "last_used_at": ago(now, days=used)}
                for ref, name, added, used in kept
            ],
        }  # fmt: skip

    @app.get("/api/plugins/custom/{name}")
    async def review(name: str, mine: Mine, world: W) -> Json:
        del mine
        found: Json | None = customize(world.clock())["reviews"].get(name)
        if found is None:
            raise HTTPException(404, "plugin.unknown_plugin")
        return found

    @app.post("/api/workspaces/{slug}/publishing/read")
    async def publishing(slug: str, body: NothingBody, mine: Mine) -> Any:  # noqa: ANN401  # JSON
        del body, mine
        _known(slug)
        return empty("P/publishing/read")

    @app.post("/api/chat-allow/grants/read")
    async def grants(body: NothingBody, mine: Mine) -> Json:
        del body, mine
        return {"grants": []}


def _not_here(app: FastAPI) -> None:
    """Every other change to what a customer connects or gives a key to. The body is never looked at."""

    async def refuse(mine: Mine) -> None:
        del mine
        raise HTTPException(409, NOT_HERE)

    for path in (
        "settings/site",
        "settings/site/options",
        *AREAS,
        *(f"{area}/{{rest:path}}" for area in AREAS),
        "workspaces/{slug}/name-check/{rest:path}",
    ):
        app.post(f"/api/{path}", name=f"not here: {path}")(refuse)
