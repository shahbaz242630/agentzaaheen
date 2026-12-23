"""GitHub read through the connection sealed in the vault, on a real database (G25).

A customer who connects GitHub only on the Customize page (F21) gets their product
documents, "Built with" and the repository list from that connection: its key is
opened from the vault for each read and its repository is the one read, even when
the workspace has no repository saved and no key was given at start. A connection
whose key can now change things is never used. Every name and key here is made up.
"""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.broker import KeySealer
from agentzaaheen.core.policy import Ledger
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.sdk import kept_id
from agentzaaheen.core.store import Connections, Database, KnowledgeRows, SlotKey, WorkspaceRow
from agentzaaheen.core.vault import Keyring, MasterKey
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tools.dashboard_adding import LaptopAdding
from tools.dashboard_github_keys import GitHubKeys, VaultGitHub
from tools.dashboard_knowledge import KnowledgeSync

TENANT = UUID("00000000-0000-4000-8000-0000000025a1")
SHOP_ID = UUID("00000000-0000-4000-8000-0000000025b1")
CAFE_ID = UUID("00000000-0000-4000-8000-0000000025b2")
SHOP = WorkspaceRow(workspace_id=SHOP_ID, slug=f"w-{SHOP_ID.hex}", name="Shop")
CAFE = WorkspaceRow(workspace_id=CAFE_ID, slug=f"w-{CAFE_ID.hex}", name="Cafe")
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
RING = Keyring([MasterKey.generate("g25-test")], "g25-test")
KEY = SecretStr("github_pat_" + "k" * 70)
REPO = "acme/shop-site"
SHA = "c" * 40
ENDS = datetime(2027, 2, 1, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP_ID, CAFE_ID))


async def _connect(db: Database, workspace: UUID = SHOP_ID, *, ends: datetime | None = None) -> None:
    """GitHub connected for one workspace, as the connect flow leaves it: the key sealed, the row live."""
    sealed = KeySealer(RING).seal(
        SlotKey(TENANT, workspace, "github", "api_key", "production"),
        KEY,
        expires_at=ends,
        access="read_only",
    )
    draft = AuditDraft(at=NOW, actor="user:owner", action="connector.connected", outcome=AuditOutcome.ALLOW,
                       reason_code="connect.accepted", correlation_id=uuid4(), project_id=workspace,
                       target_ref="connector:github", details={})  # fmt: skip
    await Connections(db.scoped(TENANT, workspace)).connect_sealed(
        "github", key=sealed, settings={"repo": REPO}, probe_codes=["probe.read.passed"], probed_at=NOW,
        by="user:owner", at=NOW, audit=Ledger(db, TENANT).chained(draft),
    )  # fmt: skip


def _vault(db: Database, ring: Keyring = RING) -> VaultGitHub:
    async def database() -> Database:
        return db

    return VaultGitHub(database, TENANT, ring)


class PretendGitHub:
    """One repository with a README; records each request's key."""

    def __init__(self) -> None:
        self.keys: set[str] = set()
        self.paths: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.keys.add(request.headers.get("Authorization", ""))
        path = request.url.path
        self.paths.append(path)
        base = f"/repos/{REPO}"
        if path == "/user/repos":
            return httpx.Response(200, json=[{"full_name": REPO}])
        if path == base:
            return httpx.Response(200, json={"default_branch": "main"})
        if path == f"{base}/git/trees/main":
            tree = [{"type": "blob", "path": "README.md", "size": 30, "sha": SHA}]
            return httpx.Response(200, json={"truncated": False, "tree": tree})
        if path == f"{base}/contents/README.md":
            text = base64.b64encode(b"# Shop\n\nHand-made cups, sent anywhere.").decode()
            return httpx.Response(200, json={"encoding": "base64", "content": text})
        return httpx.Response(404)


def test_the_vault_gives_the_connections_repository_and_key(test_db: ScratchDb) -> None:
    async def body() -> list[object]:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            vault = _vault(db)
            found = await vault.connection(SHOP_ID)
            none = await vault.connection(CAFE_ID)
            listed = [w.workspace_id for w in await vault.workspaces()]
            return [found, none, listed]

    found, none, listed = run(body())
    assert found == (REPO, KEY)
    assert none is None
    assert listed == [SHOP_ID, CAFE_ID]


def test_a_key_that_can_now_write_is_never_used(test_db: ScratchDb) -> None:
    async def body() -> object:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            await Connections(db.scoped(TENANT, SHOP_ID)).set_status(
                "github", "refused_now_writes", by="system:recheck", at=NOW
            )
            return await _vault(db).connection(SHOP_ID)

    assert run(body()) is None


@pytest.mark.parametrize("stopped", [None, "failing", "refused_now_writes", "disconnected"])
def test_a_new_project_is_offered_only_a_working_connections_key(
    test_db: ScratchDb, stopped: str | None
) -> None:
    async def body() -> list[tuple[SecretStr, WorkspaceRow | None, datetime | None]]:
        async with open_db(test_db.app_url) as db:
            await _connect(db, ends=ENDS)
            if stopped is not None:
                await Connections(db.scoped(TENANT, SHOP_ID)).set_status(
                    "github", stopped, by="system:recheck", at=NOW
                )
            keys = GitHubKeys(None, _vault(db))
            assert [h async for h in keys.held_by_others(SHOP)] == []  # never the project's own
            return [(h.key, h.workspace, await keys.ends(h)) async for h in keys.held_by_others(CAFE)]

    found = [(key, None if w is None else w.workspace_id, ends) for key, w, ends in run(body())]
    assert found == ([(KEY, SHOP_ID, ENDS)] if stopped in {None, "failing"} else [])


def test_a_connection_there_is_not_has_no_end_date(test_db: ScratchDb) -> None:
    async def body() -> datetime | None:
        async with open_db(test_db.app_url) as db:
            return await _vault(db).ends(CAFE_ID)

    assert run(body()) is None


def test_another_vault_key_never_opens_it_and_the_start_key_is_used(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    start = SecretStr("github_pat_" + "s" * 70)

    async def body() -> object:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            stranger = Keyring([MasterKey.generate("g25-test")], "g25-test")  # same id, other bytes
            keys = GitHubKeys(start, _vault(db, stranger))
            read = await keys.for_workspace(SHOP, "acme/old", use="product documents")
            return None if read is None else (read.key, read.repo, read.source)

    assert run(body()) == (start, "acme/old", "start")
    err = capsys.readouterr().err
    assert KEY.get_secret_value() not in err
    events = [json.loads(raw)["event"] for raw in err.splitlines() if raw.startswith("{")]
    assert "github_vault_unread" in events


def test_product_documents_and_the_repository_list_come_from_a_connection_made_on_the_page(
    test_db: ScratchDb, capsys: pytest.CaptureFixture[str]
) -> None:
    github = PretendGitHub()

    async def body() -> list[Any]:
        async with open_db(test_db.app_url) as db:
            keys = GitHubKeys(None, _vault(db))  # no key given at start: only the vault

            async def saved() -> dict[str, str]:
                return {}  # the project was added before GitHub was connected

            async def rows(workspace: WorkspaceRow) -> KnowledgeRows:
                return KnowledgeRows(db.scoped(TENANT, workspace.workspace_id))

            job = KnowledgeSync(
                {SHOP.slug: ("README.md",), CAFE.slug: ("README.md",)}, lambda: [SHOP, CAFE], saved, rows,
                keys=keys, clock=lambda: NOW, transport=httpx.MockTransport(github),
            )  # fmt: skip
            await job.sync()  # nothing connected yet: nothing read
            before = list(github.paths)
            await _connect(db)  # GitHub connected for the shop on the page, with no restart
            await job.sync()
            kept = await (await rows(SHOP)).known()
            adding = LaptopAdding(_NoSwitches(), keys, httpx.MockTransport(github))  # type: ignore[arg-type]
            listed = [o.repo for o in await adding.repos()]
            return [before, kept, listed]

    before, kept, listed = run(body())
    assert before == []
    assert kept == {"README.md": kept_id(SHA)}  # the blob id with how documents are cut
    assert listed == [REPO]
    assert github.keys == {f"Bearer {KEY.get_secret_value()}"}  # only the connection's key
    err = capsys.readouterr().err
    assert KEY.get_secret_value() not in err
    events = [json.loads(raw) for raw in err.splitlines() if raw.startswith("{")]
    said = [(e["event"], e.get("workspace")) for e in events]
    assert ("github_not_connected", SHOP.slug) in said
    assert ("github_key_chosen", SHOP.slug) in said
    assert ("knowledge_synced", SHOP.slug) in said
    assert ("github_not_connected", CAFE.slug) in said  # still not connected: said, never read


def test_a_wake_reads_again_before_the_round_is_due(test_db: ScratchDb) -> None:
    github = PretendGitHub()

    async def body() -> int:
        async with open_db(test_db.app_url) as db:
            await _connect(db)

            async def saved() -> dict[str, str]:
                return {}

            async def rows(workspace: WorkspaceRow) -> KnowledgeRows:
                return KnowledgeRows(db.scoped(TENANT, workspace.workspace_id))

            job = KnowledgeSync(
                {SHOP.slug: ("README.md",)}, lambda: [SHOP], saved, rows, keys=GitHubKeys(None, _vault(db)),
                clock=lambda: NOW, transport=httpx.MockTransport(github),
            )  # fmt: skip
            await job.start()
            try:
                await _until(lambda: github.paths.count(f"/repos/{REPO}/git/trees/main") == 1)
                job.wake()  # a connection changed: read again now, not in 6 hours
                await _until(lambda: github.paths.count(f"/repos/{REPO}/git/trees/main") == 2)
            finally:
                await job.close()
            return github.paths.count(f"/repos/{REPO}/git/trees/main")

    assert run(body()) == 2  # the start's round and the woken one


async def _until(check: Any, seconds: float = 10.0) -> None:
    for _ in range(int(seconds / 0.02)):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("not reached in time")


class _NoSwitches:
    """The laptop's workspaces for the list: none reads a repository yet."""

    async def repos_in_use(self) -> dict[str, str]:
        return {}
