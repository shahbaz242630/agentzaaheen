"""The Folders tab: the business's one folder, what is in it, and whether the agents may read it."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Collection, Mapping
from datetime import datetime

from fastapi import FastAPI, HTTPException
from pydantic import Field

from desk import api, files
from desk.portal import state
from desk.portal.live.common import HERE, Body, Empty, Json, Signed, options, signed
from desk.portal.live.crew import tasks
from desk.portal.live.office import FOLDER, documents, fill_folder, folder_id, folder_on
from desk.portal.live.roles import BY_ROLE
from desk.store import Tx, stamp
from desk.words import plain_text, search_words
from desk.world import Mine, W, who_is

MOST_HITS = 20
TOGETHER, PAUSE = 20_000, 0.001  # characters looked at between two pauses, and seconds


class SettingBody(Body):
    """Whether the agents may read the folder."""

    setting: str = Field(pattern=r"^(off|local_only|our_server|cloud)$")


class SignedSetting(Signed, SettingBody):
    """The same, with its yes."""


class PickBody(Signed):
    """A folder of the visitor's own computer, which this demo never reads."""

    path: str = Field(max_length=300)
    setting: str = Field(max_length=20)


def folders(tx: Tx, desk_id: str, now: datetime) -> Json:
    """The desk's folder (``Folders``)."""
    on, whole, opened = folder_on(tx, desk_id), folder_id(desk_id), stamp(now)
    row = tx.one("SELECT created_at FROM desks WHERE id = ?", desk_id)
    if row is not None:
        opened = row["created_at"]
    number = len(documents(tx, desk_id)) if on else 0
    status = {
        "state": "ready", "setting": "our_server", "indexed": number, "blocked": 0, "too_big": 0, "binary": 0,
        "online_only": 0, "unreadable": 0, "links_not_followed": 0, "too_deep": 0, "cut": False,
    }  # fmt: skip
    one = {
        "id": whole, "short_id": whole[:8], "path": "Desert Rose Trading / Office files (made up)",
        "setting": "our_server" if on else "off", "added_at": opened, "status": status if on else None,
        "indexed_at": opened if on else None, "paused": False,
    }  # fmt: skip
    return {"here": True, "folders": [one]}


def _left(tx: Tx, desk_id: str, destination: str) -> list[Json]:
    """When lines of the files went to the AI: at each task of an agent that uses both."""
    short = folder_id(desk_id)[:8]
    return [
        {
            "folder_short_id": short, "kind": "Lines", "destination": destination,
            "why": f"for {BY_ROLE[task['role']].title}'s task", "approved_by": "you", "scan": "passed",
            "at": task["started_at"],
        }
        for task in tasks(tx, desk_id)
        if task["role"] in BY_ROLE and BY_ROLE[task["role"]].job != "report" and task["started_at"]
    ][:20]  # fmt: skip


def _search(found: Mapping[str, str], wanted: Collection[str]) -> list[Json]:
    """The first lines that hold every word, one more than is shown. Slow: call it on a thread."""
    hits: list[Json] = []
    read = 0
    for name, text in found.items():
        for number, line in enumerate(text.split("\n"), start=1):
            read += len(line)
            if read >= TOGETHER:
                read = 0
                time.sleep(PAUSE)  # the app beside this thread gets the processor
            plain = plain_text(line)
            if all(word in plain for word in wanted):
                hits.append({"name": name, "line": number, "text": line.strip()[:300]})
                if len(hits) > MOST_HITS:
                    return hits
    return hits


def mine_only(desk_id: str, wanted: str) -> None:
    """Only the desk's own folder is found."""
    if wanted != folder_id(desk_id):
        raise HTTPException(404, "folders.no_such_folder")


def _close(tx: Tx, desk_id: str, now: datetime) -> None:
    """Nothing in the folder is read any more. The files stay in it, for when the owner opens it again."""
    if folder_on(tx, desk_id):
        files.close_all(tx, desk_id)
        tx.history(desk_id, now, "you", "You closed the folder: the agents read nothing in it.")
    state.keep(tx, desk_id, FOLDER, "off")


def _held(tx: Tx, desk_id: str) -> Json:
    """The files the owner may take out one by one, for the page's own list."""
    return {
        "files": [
            {**{key: row[key] for key in ("id", "name", "size", "lines", "prices")},
             "sample": row["source"] == "sample"}
            for row in files.all_of(tx, desk_id)
        ],
        "most": files.MAX_FILES,
        "kept": files.closed(tx, desk_id),  # in the closed folder: there, and read by nobody
    }  # fmt: skip


def register(app: FastAPI) -> None:
    """The routes of the Folders tab."""
    _reading_routes(app)

    @app.get(f"{HERE}/folders")
    async def listed(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            fill_folder(tx, mine, world.clock())
            return folders(tx, mine, world.clock())

    @app.post(f"{HERE}/folders")
    @app.post(f"{HERE}/folders/options")
    async def pick(body: PickBody, mine: Mine) -> Json:
        del body, mine
        raise HTTPException(409, "bridge.demo")

    @app.post(HERE + "/folders/{folder}/setting/options")
    async def setting_yes(folder: str, body: SettingBody, mine: Mine, world: W) -> Json:
        mine_only(mine, folder)
        says = "May the agents read this folder, and may short parts of it go to the AI that answers here?"
        with world.store.tx() as tx:
            return options(tx, mine, world.clock(), action="folder", about=body.setting, says=says)

    @app.post(HERE + "/folders/{folder}/setting")
    async def setting(folder: str, body: SignedSetting, mine: Mine, world: W) -> Json:
        mine_only(mine, folder)
        now = world.clock()
        if body.setting not in {"off", "our_server"}:  # the AI of this demo is not on the visitor's computer
            raise HTTPException(409, "bridge.demo_local")
        with world.store.tx() as tx:
            if body.setting == "off":
                _close(tx, mine, now)
            else:
                signed(tx, mine, now, action="folder", about=body.setting, credential=body.credential,
                       failed="folders.passkey_failed")  # fmt: skip
                if not folder_on(tx, mine):
                    files.open_all(tx, mine)
                    tx.history(mine, now, "you", "You opened the folder: the agents may read it.")
                state.keep(tx, mine, FOLDER, "on")
            return folders(tx, mine, now)

    @app.delete(HERE + "/folders/{folder}")
    async def disconnect(folder: str, mine: Mine, world: W) -> Json:
        mine_only(mine, folder)
        with world.store.tx() as tx:
            _close(tx, mine, world.clock())
            return folders(tx, mine, world.clock())


def _reading_routes(app: FastAPI) -> None:
    @app.get(HERE + "/folders/{folder}/list")
    async def browse(folder: str, mine: Mine, world: W, path: str = "") -> Json:
        mine_only(mine, folder)
        with world.store.tx() as tx:
            if path or not folder_on(tx, mine):
                raise HTTPException(404, "bridge.not_found")
            found = documents(tx, mine)
        entries = [
            {"name": name, "kind": "file", "size": len(text.encode()), "refused": None, "why": None}
            for name, text in found.items()
        ]
        return {"folder": "", "entries": entries, "cut": False}

    @app.get(HERE + "/folders/{folder}/read")
    async def read(folder: str, mine: Mine, world: W, path: str = "") -> Json:
        mine_only(mine, folder)
        with world.store.tx() as tx:
            text = documents(tx, mine).get(path) if folder_on(tx, mine) else None
        if text is None:
            raise HTTPException(404, "bridge.not_found")
        return {"name": path, "text": text, "cut": False}

    @app.get(HERE + "/folders/{folder}/search")
    async def search(folder: str, mine: Mine, world: W, q: str = "") -> Json:
        mine_only(mine, folder)
        wanted = search_words(q[:420])
        if not 1 <= len(wanted) <= 10:
            raise HTTPException(422, "bridge.bad_query")
        who = who_is(world, mine)
        if world.reading.full(who, mine):
            raise HTTPException(503, "demo.busy", headers={"Retry-After": "2"})
        async with world.reading.turn(who, mine):  # one long text at a time, as for an upload
            with world.store.tx() as tx:
                found = documents(tx, mine) if folder_on(tx, mine) else {}
            hits = await asyncio.to_thread(_search, found, wanted)
        return {"hits": hits[:MOST_HITS], "cut": len(hits) > MOST_HITS}

    @app.get(f"{HERE}/files")
    async def held(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            fill_folder(tx, mine, world.clock())
            return _held(tx, mine)

    @app.post(HERE + "/files/{file_id}/remove")
    async def take_out(file_id: str, body: Empty, mine: Mine, world: W) -> Json:
        """One file goes for good. What the website check said because of it goes at the next check."""
        del body
        with world.store.tx() as tx:
            files.remove(tx, mine, file_id, world.clock())
            return _held(tx, mine)

    @app.get(f"{HERE}/left-laptop")
    async def left(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return {"here": True, "records": _left(tx, mine, api.model_of(world)["label"])}
