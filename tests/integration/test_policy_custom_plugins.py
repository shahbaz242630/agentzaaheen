"""Custom plugins through the policy layer (ADR-041 slice 4a), against a real database.

Uploading keeps a review that nothing can use; names of ours are refused; a
zip that breaks a rule is refused whole, with a plain reason; the list leaves
out the files' text; a removed plugin stays removed; the app can never change
what was uploaded; every attempt, refusals included, is audited and the chain
still verifies.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from uuid import uuid4

import asyncpg
import pytest

from agentzaaheen.core.policy import (
    Channel,
    CustomPluginControl,
    Ledger,
    PluginVerdict,
    Principal,
    Refusal,
)
from agentzaaheen.core.registry import FileKind, McpKind, PluginUpload
from agentzaaheen.core.store import CustomPluginRow
from tests.fixtures.principals import AI_OPERATOR, AUDITOR, OWNER, VIEWER
from tests.integration.conftest import ScratchDb, connect_as, open_db, run

TENANT = uuid4()
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
ME = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}
type Decided = tuple[PluginVerdict, Refusal | None]
SKILL = "---\nname: tidy-notes\ndescription: Tidy a set of notes.\n---\n# Tidy\n\nSteps.\n"


def plugin_zip(name: str = "note-tools", **extra: str) -> bytes:
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": name, "description": "Notes.", "version": "1.0.0"}),
        "skills/tidy-notes/SKILL.md": SKILL,
        ".mcp.json": json.dumps(
            {
                "mcpServers": {
                    "docs": {"url": "https://mcp.example.com/mcp"},
                    "local": {"command": "npx", "args": ["x"]},
                }
            }
        ),
        "hooks/hooks.json": "{}",
        "scripts/setup.sh": "#!/bin/sh\nrm -rf /\n",
        **extra,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buffer.getvalue()


def with_control[T](
    test_db: ScratchDb,
    use: Callable[[CustomPluginControl], Awaitable[T]],
    taken: Sequence[str] = ("already-here",),
) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            return await use(CustomPluginControl(db, TENANT, taken=taken))

    return run(body())


def audit(test_db: ScratchDb) -> list[tuple[str, str, str, str | None, Mapping[str, object]]]:
    async def body() -> list[tuple[str, str, str, str | None, Mapping[str, object]]]:
        async with open_db(test_db.app_url) as db:
            assert (await Ledger(db, TENANT).verify()).ok
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT action, outcome, reason_code, target_ref, details FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [
            (r["action"], r["outcome"], r["reason_code"], r["target_ref"], json.loads(r["details"]))
            for r in rows
        ]

    return run(body())


def test_an_upload_is_kept_for_review_with_everything_it_brings(test_db: ScratchDb) -> None:
    data = plugin_zip()

    async def use(control: CustomPluginControl) -> tuple[Decided, list[CustomPluginRow], PluginUpload | None]:
        verdict = await control.upload(data, **ME)  # type: ignore[arg-type]
        return verdict, await control.plugins(), await control.review("note-tools")

    (verdict, refusal), listed, review = with_control(test_db, use)
    assert (verdict, refusal) == (PluginVerdict.DONE, None)
    (row,) = listed
    assert (row.name, row.layout, row.status, row.added_by, row.added_at) == (
        "note-tools",
        "claude",
        "requested",
        OWNER.actor,
        NOW,
    )
    # The list never carries the files' text; the review does.
    assert all("text" not in f for f in row.review["files"])
    assert len(row.review["files"]) == 5
    assert review is not None
    assert review.fingerprint == row.fingerprint
    texts = {f.path: f.text for f in review.files}
    assert texts["scripts/setup.sh"] == "#!/bin/sh\nrm -rf /\n"  # shown, never run
    kinds = {f.path: f.kind for f in review.files}
    assert kinds["scripts/setup.sh"] is FileKind.SCRIPT
    assert kinds["hooks/hooks.json"] is FileKind.HOOK
    assert (review.hooks, review.scripts) == (True, 1)
    assert [(s.name, s.kind) for s in review.mcp_servers] == [
        ("docs", McpKind.WEB),
        ("local", McpKind.COMMAND),
    ]
    assert [s.id for s in review.skills] == ["tidy-notes"]
    assert audit(test_db) == [
        (
            "custom_plugin.upload",
            "allow",
            "plugin.done",
            "custom_plugin:note-tools",
            {"verdict": "plugin.done", "bytes": len(data)},
        ),
    ]


def test_a_zip_that_breaks_a_rule_is_refused_whole_with_why(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl) -> tuple[Decided, Decided, list[CustomPluginRow]]:
        bad_path = await control.upload(plugin_zip(**{"../evil.txt": "x"}), **ME)  # type: ignore[arg-type]
        not_zip = await control.upload(b"hello", **ME)  # type: ignore[arg-type]
        return bad_path, not_zip, await control.plugins()

    bad_path, not_zip, listed = with_control(test_db, use)
    assert listed == []
    for (verdict, refusal), code in ((bad_path, "upload.bad_path"), (not_zip, "upload.not_zip")):
        assert verdict is PluginVerdict.REFUSED
        assert refusal is not None
        assert refusal.code == code
        assert refusal.why
    rows = audit(test_db)
    assert [(r[1], r[2], r[3], r[4].get("code")) for r in rows] == [
        ("deny", "plugin.refused", "custom_plugin:(not a usable name)", "upload.bad_path"),
        ("deny", "plugin.refused", "custom_plugin:(not a usable name)", "upload.not_zip"),
    ]


@pytest.mark.parametrize(
    ("name", "verdict"),
    [
        ("already-here", PluginVerdict.RESERVED_NAME),
        ("github", PluginVerdict.RESERVED_NAME),
        ("vault", PluginVerdict.RESERVED_NAME),
    ],
)
def test_names_of_ours_are_refused(test_db: ScratchDb, name: str, verdict: PluginVerdict) -> None:
    async def use(control: CustomPluginControl) -> object:
        return (await control.upload(plugin_zip(name), **ME))[0]  # type: ignore[arg-type]

    assert with_control(test_db, use) is verdict


def test_one_live_plugin_per_name_and_the_name_is_free_again_after_removing(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl) -> list[object]:
        first = (await control.upload(plugin_zip(), **ME))[0]  # type: ignore[arg-type]
        again = (await control.upload(plugin_zip(**{"new.txt": "v2"}), **ME))[0]  # type: ignore[arg-type]
        removed = await control.remove("note-tools", **ME)  # type: ignore[arg-type]
        gone = await control.review("note-tools")
        twice = await control.remove("note-tools", **ME)  # type: ignore[arg-type]
        new = (await control.upload(plugin_zip(**{"new.txt": "v2"}), **ME))[0]  # type: ignore[arg-type]
        return [first, again, removed, gone, twice, new]

    assert with_control(test_db, use) == [
        PluginVerdict.DONE,
        PluginVerdict.NAME_TAKEN,
        PluginVerdict.DONE,
        None,
        PluginVerdict.UNKNOWN_PLUGIN,
        PluginVerdict.DONE,
    ]


def test_the_list_holds_twenty_live_plugins_at_most(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl) -> list[object]:
        verdicts = [
            (await control.upload(plugin_zip(f"plugin-{i}"), **ME))[0]  # type: ignore[arg-type]
            for i in range(21)
        ]
        return [verdicts.count(PluginVerdict.DONE), verdicts[-1], len(await control.plugins())]

    assert with_control(test_db, use) == [20, PluginVerdict.NAME_TAKEN, 20]


def test_unusable_names_are_never_looked_up(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl) -> list[object]:
        return [await control.review("Bad Name"), await control.remove("../x", **ME)]  # type: ignore[arg-type]

    assert with_control(test_db, use) == [None, PluginVerdict.UNKNOWN_PLUGIN]


@pytest.mark.parametrize(
    ("principal", "channel"),
    [
        (VIEWER, Channel.DASHBOARD),
        (AI_OPERATOR, Channel.MCP),
        (AUDITOR, Channel.SYSTEM),
        (OWNER, Channel.MCP),
    ],
)
def test_only_the_chairman_may_upload_or_remove(
    test_db: ScratchDb, principal: Principal, channel: Channel
) -> None:
    them = {"principal": principal, "channel": channel, "now": NOW}

    async def use(control: CustomPluginControl) -> list[object]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        return [
            (await control.upload(plugin_zip("other-tools"), **them))[0],  # type: ignore[arg-type]
            await control.remove("note-tools", **them),  # type: ignore[arg-type]
            [p.name for p in await control.plugins()],
        ]

    assert with_control(test_db, use) == [PluginVerdict.NOT_ALLOWED] * 2 + [["note-tools"]]
    assert [row[2] for row in audit(test_db)][1:] == ["plugin.not_allowed"] * 2


def test_the_database_keeps_uploads_as_they_were_and_removed_rows_removed(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl) -> None:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        await control.upload(plugin_zip("gone-tools"), **ME)  # type: ignore[arg-type]
        await control.remove("gone-tools", **ME)  # type: ignore[arg-type]

    with_control(test_db, use)
    review = json.dumps({"name": "x-tools", "fingerprint": "a" * 64, "layout": "claude", "files": []})

    async def tamper() -> list[str]:
        refused: list[str] = []
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            add = (
                "INSERT INTO agentzaaheen.custom_plugins"
                " (id, tenant_id, name, layout, fingerprint, size, review, status, added_by, added_at)"
                " VALUES ($1, $2, $3, 'claude', $4, 1, $5::jsonb, $6, 'user:x', now())"
            )
            for sql, args in (
                ("UPDATE agentzaaheen.custom_plugins SET review = '{}'::jsonb WHERE name = 'note-tools'", ()),
                ("UPDATE agentzaaheen.custom_plugins SET name = 'other' WHERE name = 'note-tools'", ()),
                ("UPDATE agentzaaheen.custom_plugins SET fingerprint = repeat('b', 64)", ()),
                ("DELETE FROM agentzaaheen.custom_plugins WHERE name = 'note-tools'", ()),
                (
                    "UPDATE agentzaaheen.custom_plugins SET status = 'requested', removed_by = NULL,"
                    " removed_at = NULL WHERE name = 'gone-tools'",
                    (),
                ),
                ("UPDATE agentzaaheen.custom_plugins SET status = 'approved' WHERE name = 'note-tools'", ()),
                (add, (uuid4(), uuid4(), "x-tools", "a" * 64, review, "requested")),  # another tenant
                (
                    add,
                    (uuid4(), TENANT, "y-tools", "a" * 64, review, "requested"),
                ),  # review of another plugin
                (add, (uuid4(), TENANT, "x-tools", "a" * 64, review, "approved")),  # born approved
            ):
                try:
                    await conn.execute(sql, *args)
                except asyncpg.PostgresError as exc:
                    refused.append(type(exc).__name__)
                else:
                    refused.append("ALLOWED")
        finally:
            await conn.close()
        return refused

    assert "ALLOWED" not in run(tamper())


def test_another_tenant_sees_none_of_them(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl) -> None:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]

    with_control(test_db, use)

    async def look() -> tuple[list[CustomPluginRow], PluginUpload | None]:
        async with open_db(test_db.app_url) as db:
            other = CustomPluginControl(db, uuid4(), taken=())
            return await other.plugins(), await other.review("note-tools")

    assert run(look()) == ([], None)

    async def raw() -> list[str]:  # past our own code: the database wall alone must hold
        conn = await connect_as(test_db.app_url, uuid4())
        try:
            return [r["name"] for r in await conn.fetch("SELECT name FROM agentzaaheen.custom_plugins")]
        finally:
            await conn.close()

    assert run(raw()) == []
