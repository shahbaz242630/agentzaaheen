"""Approving skills from an uploaded plugin (ADR-041 slice 4b), against a real database.

Windows Hello signs one upload with exactly the ticked skills; only usable
skills of that upload can be ticked; the chat then gets exactly the text
that was read; switching off takes them away at once without a passkey; the
database refuses any approval that names a skill the upload does not have.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from uuid import uuid4

import asyncpg
import pytest

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    Channel,
    CustomPluginControl,
    Ledger,
    PluginSkill,
    PluginVerdict,
    Principal,
)
from agentzaaheen.core.registry import Invocation
from tests.fixtures.principals import MEMBER, OWNER, VIEWER
from tests.integration.conftest import ScratchDb, connect_as, open_db, run

TENANT = uuid4()
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
ME = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}


def skill(name: str, body: str, *, manual: bool = False) -> str:
    extra = "disable-model-invocation: true\n" if manual else ""
    return f"---\nname: {name}\ndescription: The {name} steps.\n{extra}---\n{body}\n"


def plugin_zip(name: str = "note-tools", **extra: str) -> bytes:
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": name}),
        "skills/tidy/SKILL.md": skill("tidy", "# Tidy\n\nSort the notes by date."),
        "skills/sum-up/SKILL.md": skill("sum-up", "Write three lines.", manual=True),
        "skills/broken/SKILL.md": "no header",
        "skills/twin/SKILL.md": skill("twin", "One."),
        "more/twin/SKILL.md": skill("twin", "Two."),
        **extra,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buffer.getvalue()


class FakeHello:
    """Signs exactly the purpose asked for: an answer is good only for that purpose."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.asked.append(purpose)
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return NOW if answer.get("signed") == purpose else None


def with_control[T](test_db: ScratchDb, use: Callable[[CustomPluginControl, FakeHello], Awaitable[T]]) -> T:
    hello = FakeHello()

    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            control = CustomPluginControl(db, TENANT, taken=(), passkeys=hello)
            return await use(control, hello)

    return run(body())


async def fingerprint_of(control: CustomPluginControl, name: str = "note-tools") -> str:
    review = await control.review(name)
    assert review is not None
    return review.fingerprint


async def approve(
    control: CustomPluginControl, hello: FakeHello, skills: Sequence[str], name: str = "note-tools"
) -> PluginVerdict:
    """Ask, have Windows Hello sign what was asked for, send it signed."""
    print_ = await fingerprint_of(control, name)
    assert (
        await control.approve(name, print_, skills, None, now=NOW, principal=OWNER)
        is PluginVerdict.NEEDS_PASSKEY
    )
    options = await control.approve_options(name, print_, skills)
    return await control.approve(
        name, print_, skills, {"signed": options["challenge"]}, now=NOW, principal=OWNER
    )


def test_approving_signs_exactly_the_ticked_skills_and_the_chat_gets_their_text(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl, hello: FakeHello) -> tuple[object, list[PluginSkill], object]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        done = await approve(control, hello, ["tidy", "sum-up"])
        (row,) = await control.plugins()
        return done, await control.skills_on(), row.approval

    done, skills, approval = with_control(test_db, use)
    assert done is PluginVerdict.DONE
    assert [(s.choice, s.invocation, s.instructions) for s in skills] == [
        ("note-tools/sum-up", Invocation.MANUAL, "Write three lines."),
        ("note-tools/tidy", Invocation.AUTO, "# Tidy\n\nSort the notes by date."),
    ]
    assert approval is not None
    assert [skill_id for skill_id, _ in approval.skills] == ["sum-up", "tidy"]  # type: ignore[attr-defined]


def test_a_signature_for_other_skills_approves_nothing(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl, hello: FakeHello) -> list[object]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        print_ = await fingerprint_of(control)
        only_tidy = await control.approve_options("note-tools", print_, ["tidy"])
        both = await control.approve(
            "note-tools",
            print_,
            ["tidy", "sum-up"],
            {"signed": only_tidy["challenge"]},
            now=NOW,
            principal=OWNER,
        )
        return [both, await control.skills_on(), [p.status for p in await control.plugins()]]

    assert with_control(test_db, use) == [PluginVerdict.PASSKEY_FAILED, [], ["requested"]]


def test_the_purpose_names_the_upload_and_the_skills(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl, hello: FakeHello) -> list[str]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        print_ = await fingerprint_of(control)
        await control.approve_options("note-tools", print_, ["tidy"])
        await control.approve_options("note-tools", print_, ["tidy", "tidy"])  # the same set
        await control.approve_options("note-tools", print_, ["sum-up", "tidy"])
        return hello.asked

    first, again, other = with_control(test_db, use)
    assert first.startswith("step:plugin-approve:")
    assert first == again
    assert other != first


@pytest.mark.parametrize(
    ("skills", "verdict"),
    [
        ([], PluginVerdict.NO_SKILLS),
        (["broken"], PluginVerdict.UNKNOWN_SKILL),  # the review found a problem: never usable
        (["nowhere"], PluginVerdict.UNKNOWN_SKILL),
        (["tidy", "nowhere"], PluginVerdict.UNKNOWN_SKILL),
        (["twin"], PluginVerdict.UNKNOWN_SKILL),  # named, but two skills share the name: a problem
    ],
)
def test_only_usable_skills_of_this_upload_can_be_ticked(
    test_db: ScratchDb, skills: list[str], verdict: PluginVerdict
) -> None:
    async def use(control: CustomPluginControl, hello: FakeHello) -> list[object]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        print_ = await fingerprint_of(control)
        with pytest.raises(PasskeyError) as refused:
            await control.approve_options("note-tools", print_, skills)
        return [
            refused.value.code,
            await control.approve("note-tools", print_, skills, {"x": 1}, now=NOW, principal=OWNER),
        ]

    assert with_control(test_db, use) == [verdict.value, verdict]


def test_a_skill_too_long_to_show_cannot_be_approved_unread(test_db: ScratchDb) -> None:
    long_body = "x" * (300 * 1024)

    async def use(control: CustomPluginControl, hello: FakeHello) -> object:
        data = plugin_zip(**{"skills/huge/SKILL.md": skill("huge", long_body)})
        await control.upload(data, **ME)  # type: ignore[arg-type]
        return await control.approve(
            "note-tools", await fingerprint_of(control), ["huge"], None, now=NOW, principal=OWNER
        )

    assert with_control(test_db, use) is PluginVerdict.UNKNOWN_SKILL


def test_the_upload_seen_must_be_the_one_kept(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl, hello: FakeHello) -> list[object]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        stale = await control.approve("note-tools", "0" * 64, ["tidy"], None, now=NOW, principal=OWNER)
        unknown = await control.approve("other-tools", "0" * 64, ["tidy"], None, now=NOW, principal=OWNER)
        odd = await control.approve("Odd Name", "0" * 64, ["tidy"], None, now=NOW, principal=OWNER)
        return [stale, unknown, odd]

    assert with_control(test_db, use) == [
        PluginVerdict.CHANGED,
        PluginVerdict.UNKNOWN_PLUGIN,
        PluginVerdict.UNKNOWN_PLUGIN,
    ]


def test_switching_off_takes_the_skills_away_at_once_without_a_passkey(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl, hello: FakeHello) -> list[object]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        await approve(control, hello, ["tidy"])
        again = await control.approve(
            "note-tools", await fingerprint_of(control), ["tidy"], None, now=NOW, principal=OWNER
        )
        off = await control.switch_off("note-tools", **ME)  # type: ignore[arg-type]
        twice = await control.switch_off("note-tools", **ME)  # type: ignore[arg-type]
        nowhere = await control.switch_off("other-tools", **ME)  # type: ignore[arg-type]
        (row,) = await control.plugins()
        return [again, off, twice, nowhere, row.status, row.approval, await control.skills_on()]

    assert with_control(test_db, use) == [
        PluginVerdict.ALREADY_APPROVED,
        PluginVerdict.DONE,
        PluginVerdict.NOT_ON,
        PluginVerdict.UNKNOWN_PLUGIN,
        "requested",
        None,
        [],
    ]


def test_removing_an_approved_plugin_takes_its_skills_away(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl, hello: FakeHello) -> list[object]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        await approve(control, hello, ["tidy"])
        removed = await control.remove("note-tools", **ME)  # type: ignore[arg-type]
        return [removed, await control.skills_on(), await control.plugins()]

    assert with_control(test_db, use) == [PluginVerdict.DONE, [], []]


def test_only_the_chairman_may_switch_off_and_every_step_is_audited(test_db: ScratchDb) -> None:
    viewer = {"principal": VIEWER, "channel": Channel.DASHBOARD, "now": NOW}

    async def use(control: CustomPluginControl, hello: FakeHello) -> list[object]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        await approve(control, hello, ["tidy"])
        return [await control.switch_off("note-tools", **viewer), len(await control.skills_on())]  # type: ignore[arg-type]

    assert with_control(test_db, use) == [PluginVerdict.NOT_ALLOWED, 1]

    async def audit() -> list[tuple[str, str, str]]:
        async with open_db(test_db.app_url) as db:
            assert (await Ledger(db, TENANT).verify()).ok
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            rows = await conn.fetch(
                "SELECT action, outcome, reason_code FROM agentzaaheen.audit_log"
                " WHERE tenant_id = $1 ORDER BY seq",
                TENANT,
            )
        finally:
            await conn.close()
        return [(r["action"], r["outcome"], r["reason_code"]) for r in rows]

    assert run(audit()) == [
        ("custom_plugin.upload", "allow", "plugin.done"),
        ("custom_plugin.approve", "allow", "plugin.done"),
        ("custom_plugin.switch_off", "deny", "plugin.not_allowed"),
    ]


def test_without_windows_hello_nothing_can_be_approved(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        async with open_db(test_db.app_url) as db:
            control = CustomPluginControl(db, TENANT, taken=())
            await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
            print_ = await fingerprint_of(control)
            with pytest.raises(PasskeyError):
                await control.approve_options("note-tools", print_, ["tidy"])
            return [
                await control.approve(
                    "note-tools", print_, ["tidy"], {"signed": "x"}, now=NOW, principal=OWNER
                )
            ]

    assert run(body()) == [PluginVerdict.NOT_ALLOWED]


def test_the_database_refuses_approvals_of_skills_the_upload_does_not_have(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl, hello: FakeHello) -> tuple[str, str]:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        await control.upload(plugin_zip("other-tools"), **ME)  # type: ignore[arg-type]
        await approve(control, hello, ["tidy"], "other-tools")
        review = await control.review("note-tools")
        assert review is not None
        tidy = next(s.fingerprint for s in review.skills if s.id == "tidy") or ""
        twin = next(s.fingerprint for s in review.skills if s.id == "twin") or ""
        return tidy, twin

    tidy, twin = with_control(test_db, use)

    async def tamper() -> list[str]:
        refused: list[str] = []
        conn = await connect_as(test_db.app_url, TENANT)
        try:
            skills_sql = "UPDATE agentzaaheen.custom_plugins SET approved_skills = $1::jsonb WHERE name = $2"
            approve_sql = (
                "UPDATE agentzaaheen.custom_plugins SET status = 'approved', approved_by = 'user:x',"
                " approved_at = now(), approved_skills = $1::jsonb WHERE name = 'note-tools'"
            )
            for sql, args in (
                (approve_sql, (json.dumps([{"id": "nowhere", "fingerprint": tidy}]),)),
                (approve_sql, (json.dumps([{"id": "tidy", "fingerprint": "f" * 64}]),)),
                (approve_sql, (json.dumps([{"id": "broken", "fingerprint": None}]),)),
                (approve_sql, (json.dumps([{"id": "twin", "fingerprint": twin}]),)),
                (approve_sql, (json.dumps(["tidy"]),)),
                (approve_sql, (json.dumps([]),)),
                ("UPDATE agentzaaheen.custom_plugins SET status = 'approved' WHERE name = 'note-tools'", ()),
                (skills_sql, (json.dumps([{"id": "tidy", "fingerprint": tidy}]), "note-tools")),
                (skills_sql, (json.dumps([{"id": "broken", "fingerprint": None}]), "other-tools")),
                ("UPDATE agentzaaheen.custom_plugins SET review = review WHERE name = 'other-tools'", ()),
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


def test_a_member_may_not_approve_skills(test_db: ScratchDb) -> None:
    async def use(control: CustomPluginControl, hello: FakeHello) -> object:
        await control.upload(plugin_zip(), **ME)  # type: ignore[arg-type]
        (row,) = await control.plugins()
        return await control.approve(
            "note-tools", row.fingerprint, ["tidy"], {"id": "x"}, now=NOW, principal=MEMBER
        )

    assert with_control(test_db, use) is PluginVerdict.NOT_ALLOWED  # an admin or the owner approves (ADR-042)
