"""``findings.read`` (quality #4): what it takes, what it shows, and that it reads only its own workspace."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agentzaaheen.core.api import findings_reads
from agentzaaheen.core.api.findings_reads import (
    FINDINGS_READ,
    FINDINGS_READ_SPEC,
    FINDINGS_TOOLS,
    MAX_LINE_CHARS,
    MAX_SHOWN,
    FindingsReads,
    asked,
    finding_text,
    findings_text,
)
from agentzaaheen.core.policy import RunTools
from agentzaaheen.core.runner.tool_loop import team_about
from agentzaaheen.core.sdk import DataClass, SourceError, SourceErrorCode, ToolLevel, Trust, WrongRequestError
from agentzaaheen.core.store import StoreError, StoreErrorCode, TeamFinding, WorkspaceRow

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
SHOP = WorkspaceRow(UUID("00000000-0000-4000-8000-0000000000d1"), "shop", "Shop")
TENANT = UUID("00000000-0000-4000-8000-000000000001")


def _finding(n: int = 0, **more: Any) -> TeamFinding:
    fields: dict[str, Any] = {
        "created_at": NOW - timedelta(minutes=n),
        "role": "analytics",
        "kind": "info",
        "severity": "P3",
        "status": "open",
        "title": f"Signups rose {n}",
        "body": "\n\nUp a fifth this week [1].\nSecond line.",
        **more,
    }
    return TeamFinding(**fields)


class Scope:
    """A database handle that remembers which workspace it was opened for."""

    def __init__(self, tenant: UUID, workspace: UUID | None) -> None:
        self.tenant_id, self.workspace = tenant, workspace


class Db:
    def __init__(self) -> None:
        self.opened: list[tuple[UUID, UUID | None]] = []

    def scoped(self, tenant: UUID, workspace: UUID | None = None) -> Scope:
        self.opened.append((tenant, workspace))
        return Scope(tenant, workspace)


class Rows:
    """Stands in for ``TeamFindings``: answers ``found`` (or raises ``error``) and keeps what was asked."""

    found: list[TeamFinding] = []  # noqa: RUF012  # set per test
    error: StoreError | None = None
    asked: list[tuple[UUID | None, datetime, str | None, int]] = []  # noqa: RUF012

    def __init__(self, scope: Scope) -> None:
        self.scope = scope

    async def since(self, since: datetime, *, role: str | None = None, limit: int = 20) -> list[TeamFinding]:
        Rows.asked.append((self.scope.workspace, since, role, limit))
        if Rows.error is not None:
            raise Rows.error
        return Rows.found[:limit]

    async def held_back(self, _since: datetime, *, role: str | None = None) -> int:
        return 0


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Db:
    monkeypatch.setattr(findings_reads, "TeamFindings", Rows)
    Rows.found, Rows.error, Rows.asked = [], None, []
    return Db()


def _tool(db: Db) -> RunTools:
    async def opened() -> Db:
        return db

    reads = FindingsReads(opened, TENANT, lambda wid: SHOP if wid == SHOP.workspace_id else None, lambda: NOW)  # type: ignore[arg-type]
    return asyncio.run(reads.tools_for(SHOP.workspace_id))


def call(tools: RunTools, args: dict[str, object]) -> str:
    async def go() -> str:
        return await tools.runs[FINDINGS_READ](args, None)

    return asyncio.run(go())


def test_the_tool_is_an_internal_untrusted_read() -> None:
    assert FINDINGS_TOOLS == {FINDINGS_READ: FINDINGS_READ_SPEC}
    assert FINDINGS_READ_SPEC.level is ToolLevel.READ
    assert FINDINGS_READ_SPEC.output_data_class is DataClass.INTERNAL
    assert FINDINGS_READ_SPEC.result_trust is Trust.UNTRUSTED
    assert FINDINGS_READ_SPEC.outbound is False
    assert '{"days": 1 to 30}' in FINDINGS_READ_SPEC.description


@pytest.mark.parametrize(
    ("args", "wanted"),
    [
        ({}, (1, None)),
        ({"days": 30}, (30, None)),
        ({"role": "head-of-operations", "days": 2}, (2, "head-of-operations")),
    ],
)
def test_it_takes_days_and_a_role(args: dict[str, object], wanted: tuple[int, str | None]) -> None:
    assert asked(args) == wanted


@pytest.mark.parametrize(
    ("args", "why"),
    [
        ({"days": 0}, "days must be"),
        ({"days": 31}, "days must be"),
        ({"days": True}, "days must be"),
        ({"days": "7"}, "days must be"),
        ({"role": "Analytics"}, "role must be"),
        ({"role": 3}, "role must be"),
        ({"role": "a" * 65}, "role must be"),
        ({"project": "other"}, "1 argument(s) this tool does not know"),
    ],
)
def test_anything_else_is_refused_in_plain_words(args: dict[str, object], why: str) -> None:
    with pytest.raises(WrongRequestError) as caught:
        asked(args)
    assert caught.value.advice.startswith("Not read: ")
    assert why in caught.value.advice
    assert "findings.read takes" in caught.value.advice


def test_a_finding_shows_when_who_what_and_its_first_line_without_source_numbers() -> None:
    assert finding_text(_finding()) == (
        "- 2026-12-21 09:00 UTC | analytics | info P3 | open | UNCONFIRMED: Signups rose 0\n"
        "  rests on: nothing (its run read nothing), so never report it as fact: say it is unconfirmed\n"
        "  Up a fifth this week."
    )
    bare = finding_text(_finding(role=None, body="")).splitlines()[0]
    assert bare == (
        "- 2026-12-21 09:00 UTC | no role (not an agent's run) | info P3 | open | UNCONFIRMED: Signups rose 0"
    )
    long = finding_text(_finding(body="x" * 500))
    assert long.endswith("…")
    assert len(long.splitlines()[2].strip()) == MAX_LINE_CHARS


def test_the_answer_says_what_was_asked_and_how_many_are_shown() -> None:
    since = NOW - timedelta(days=1)
    assert findings_text([], since=since, days=1, role=None) == (
        "This project's findings since 2026-12-20 09:00 UTC (the last day), newest first: none."
    )
    many = [_finding(n) for n in range(MAX_SHOWN + 1)]
    text = findings_text(many, since=since, days=7, role="analytics")
    assert text.startswith("This project's the analytics role's findings since")
    assert f"{MAX_SHOWN} shown; only the newest {MAX_SHOWN} are shown. Each was true at its time" in text
    assert "the last 7 days" in text
    assert f"Signups rose {MAX_SHOWN}" not in text


def test_a_run_reads_only_the_workspace_it_works_in(db: Db) -> None:
    Rows.found = [_finding()]
    text = call(_tool(db), {"days": 3, "role": "analytics"})
    assert db.opened == [(TENANT, SHOP.workspace_id)]
    assert Rows.asked == [(SHOP.workspace_id, NOW - timedelta(days=3), "analytics", MAX_SHOWN + 1)]
    assert "Signups rose 0" in text


def test_a_bad_call_opens_nothing(db: Db) -> None:
    with pytest.raises(WrongRequestError, match="Not read:"):
        call(_tool(db), {"days": 99})
    assert db.opened == []


def test_a_store_failure_reaches_the_door_as_a_source_failure(db: Db) -> None:
    Rows.error = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    with pytest.raises(SourceError) as failed:
        call(_tool(db), {})
    assert failed.value.code is SourceErrorCode.UNAVAILABLE


def test_an_unknown_or_archived_workspace_gets_nothing(db: Db) -> None:
    async def opened() -> Db:
        return db

    reads = FindingsReads(opened, TENANT, lambda _wid: None, lambda: NOW)  # type: ignore[arg-type]
    assert asyncio.run(reads.tools_for(SHOP.workspace_id)) == RunTools()


def test_a_finding_says_what_it_rests_on_and_the_newest_of_a_role_says_more() -> None:
    newest = _finding(0, tools=("github.read",), links=("https://a.example/1",))
    older = _finding(5)
    said = findings_text([newest, older], since=NOW, days=1, role=None, held_back=2)
    assert "rests on: github.read; pages: a.example/1" in said
    assert "rests on: nothing (" in said
    assert said.count("Second line.") == 1  # only the newest one's body goes past its first line
    assert "2 more not shown to you, because they may hold customer details" in said


def test_each_finding_says_how_old_it_is_and_the_run_still_recognises_its_line() -> None:
    now = NOW + timedelta(hours=26)
    text = findings_text([_finding()], since=now - timedelta(days=7), days=7, role=None)
    assert "- 2026-12-21 09:00 UTC (26 hours ago) | analytics |" in text
    assert "never as today's news" in text
    assert team_about("How did signups go?", text) == ("2026-12-21 09:00 UTC by analytics",)
