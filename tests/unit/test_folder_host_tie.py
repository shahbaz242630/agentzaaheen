"""A folder's "Your model host (private)" approval is tied to one host and pauses on change (ADR-046 s4).

- Passages and ``folder.search`` come only from folders approved for the chat's host as it is now,
  and only while customer data may go to it (asked each time).
- The page shows such a folder as paused, so the owner knows to approve it again.

The folders and the bridge are faked; the real database is in ``tests/integration/test_folder_host_tie.py``.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.api.folder_passages import FOLDER_SEARCH, FolderPassages
from agentzaaheen.core.api.folders import LaptopFolders
from agentzaaheen.core.policy import ModelHost
from agentzaaheen.core.policy.model_trust import url_hash
from agentzaaheen.core.store import FolderRow, WorkspaceRow
from tests.integration.conftest import run
from tests.unit.test_log_door_lines import lines

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
GPU = UUID("00000000-0000-4000-8000-00000000c001")
BASE = "https://gpu.example.com"
WORKSPACE = WorkspaceRow(workspace_id=uuid4(), slug="acme", name="Acme")
HOST = ModelHost(
    "office-gpu", "openai_compatible", BASE, "qwen3:8b", "private", frozenset({"chat"}), host_id=GPU
)


def _folder(setting: str = "our_server", host: UUID | None = GPU, digest: str | None = None) -> FolderRow:
    return FolderRow(
        id=uuid4(),
        short_id=uuid4().hex[:8],
        path="C:\\Work",
        setting=setting,  # type: ignore[arg-type]  # a test's stand-in
        added_at=NOW,
        changed_at=NOW,
        signed_at=NOW,
        status=None,
        indexed_at=None,
        approved_host=host,
        approved_host_hash=None if host is None else (digest or url_hash(BASE)),
    )


class Recorded:
    def __init__(self) -> None:
        self.items: list[Any] = []

    async def record(self, items: Any, **_: Any) -> None:
        self.items.extend(items)


class Control:
    """Only what the passages and the list ask of the folder control."""

    def __init__(self, folders: list[FolderRow]) -> None:
        self._folders = folders
        self.left = Recorded()

    async def folders(self, workspace: WorkspaceRow) -> list[FolderRow]:
        return self._folders

    def left_rows(self, workspace: WorkspaceRow) -> Recorded:
        return self.left

    async def approver(self) -> str:
        return "user:0f0f0f0f-0000-4000-8000-000000000001"


def _passages(control: Control, host: ModelHost | None) -> FolderPassages:
    async def opened() -> Any:
        return control

    async def private_host() -> ModelHost | None:
        return host

    return FolderPassages(
        opened,
        home=Path("/nowhere"),
        env={},
        clock=lambda: NOW,
        workspace_of=lambda _: WORKSPACE,
        private_host=private_host,
    )


@pytest.mark.parametrize(
    ("folder", "offered"),
    [
        (_folder(), True),
        (_folder(host=uuid4()), False),  # approved for another host (the old row of a replaced one)
        (_folder(digest="0" * 64), False),  # the same id, another address: never, but checked anyway
        (_folder(host=None), False),  # approved before any tie and not linked by the backfill
        (_folder(setting="local_only", host=None), False),
    ],
)
def test_folder_search_is_offered_only_for_folders_approved_for_this_host(
    folder: FolderRow, offered: bool
) -> None:
    tools = run(_passages(Control([folder]), HOST).tools_for(WORKSPACE.workspace_id))
    assert (FOLDER_SEARCH in tools.specs) is offered


def test_nothing_is_offered_or_sent_while_the_host_may_not_have_customer_data(
    capsys: pytest.CaptureFixture[str],
) -> None:
    control = Control([_folder()])
    passages = _passages(control, None)
    assert run(passages.tools_for(WORKSPACE.workspace_id)).specs == {}
    found = run(passages.search(WORKSPACE, "invoice totals for march"))
    assert (found.text, found.labels) == ("", ())
    assert control.left.items == []
    assert lines(capsys, "model_host_data_closed")[-1]["use"] == "folder passages"


def test_with_no_room_left_no_folder_is_even_asked_for_so_nothing_is_recorded() -> None:
    class Untouched(Control):
        async def folders(self, workspace: WorkspaceRow) -> list[FolderRow]:
            raise AssertionError("no room: the folders are not read")

    control = Untouched([_folder()])
    found = run(_passages(control, HOST).search(WORKSPACE, "invoice totals for march", room=0))
    assert (found.text, found.labels) == ("", ())
    assert control.left.items == []


def test_without_a_gate_every_our_server_folder_is_searched_as_before() -> None:
    async def opened() -> Any:
        return Control([_folder(host=None)])

    passages = FolderPassages(opened, home=Path("/nowhere"), env={}, clock=lambda: NOW,
                              workspace_of=lambda _: WORKSPACE)  # fmt: skip
    assert FOLDER_SEARCH in run(passages.tools_for(WORKSPACE.workspace_id)).specs


def _laptop(control: Control, host: ModelHost | None, *, gated: bool = True) -> LaptopFolders:
    async def opened() -> Any:
        return control

    async def private_host() -> ModelHost | None:
        return host

    return LaptopFolders(opened, home=Path("/nowhere"), env={}, private_host=private_host if gated else None)


def test_the_page_shows_a_folder_approved_for_another_host_as_paused() -> None:
    tied, other, local = _folder(), _folder(host=uuid4()), _folder(setting="local_only", host=None)
    listed = run(_laptop(Control([tied, other, local]), HOST).listed(WORKSPACE))
    assert [f.paused for f in listed.folders] == [False, True, False]
    closed = run(_laptop(Control([tied]), None).listed(WORKSPACE))
    assert [f.paused for f in closed.folders] == [True]  # nothing goes while the host is closed
    moved = run(_laptop(Control([tied]), replace(HOST, host_id=uuid4())).listed(WORKSPACE))
    assert [f.paused for f in moved.folders] == [True]
    ungated = run(_laptop(Control([other]), None, gated=False).listed(WORKSPACE))
    assert [f.paused for f in ungated.folders] == [False]
