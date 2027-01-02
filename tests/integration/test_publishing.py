"""Publishing an accepted result, on a real database (migration 0080, ADR-SEC-024).

The set-up and the publishing rules run whole: the real store, the real GitHub client over a pretend GitHub
(``tests.fixtures.publish_world``), and stand-ins for passkeys and the vault. What the database itself holds
to is tried with hand-written SQL. Every repository, key, title and name here is made up; no call
reaches GitHub.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import FixedNames, KnownNames
from agentzaaheen.core.policy import Ledger, Principal, Role
from agentzaaheen.core.policy.chain_results import ChainResult, ChainResults
from agentzaaheen.core.policy.clean_draft import CLAIMS_OUT, MARKS_OUT, NOTES_OUT
from agentzaaheen.core.policy.publisher import (
    PUBLISHER_SAYS,
    PublisherCode,
    PublisherControl,
    connect_purpose,
    folder_purpose,
    publisher_says,
)
from agentzaaheen.core.policy.publishing import SAYS, NotNow, Preview, PublishCode, Publishing
from agentzaaheen.core.sdk import DataClass, Finding
from agentzaaheen.core.sdk.own_notes import with_notes
from agentzaaheen.core.sdk.publish import (
    CONNECTOR,
    FilePlan,
    Protection,
    Trace,
    branch_name,
    close_purpose,
    publish_purpose,
)
from agentzaaheen.core.store import (
    AuditRows,
    ChainReview,
    ChainReviews,
    Database,
    KillSwitchRows,
    ResultDecision,
    ReviewVerdict,
    SealedRow,
    SealedSecrets,
    SlotKey,
    StoreError,
    SwitchScope,
)
from agentzaaheen.core.store.board_fixes import BoardFix
from agentzaaheen.core.store.publications import (
    NewPublication,
    PublicationRow,
    Publications,
    Publishers,
)
from agentzaaheen.core.store.workspaces import StateChange, WorkspaceLifecycle
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER
from tests.fixtures.publish_world import KEY, REPO, GitHubWorld, answers, lost, unreachable
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_agent_chains import CAFE, SHOP, TENANT
from tests.integration.test_chain_reviews import _finished_run
from tests.integration.test_policy_ledger import draft
from tests.integration.test_store_records import finding
from tests.unit.test_policy_email_send import _Hello, _Sealer

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
SIGNED: dict[str, object] = {"id": "signed"}
FOLDER = "content/blog"
BOARD = Principal(role=Role.BOARD)
ARTICLE = Finding.model_copy(
    finding(None), update={"title": "Garden tips", "body": "Water early. See https://example.com/water."}
)
PATH = "content/blog/2026-12-23-garden-tips.md"
NAMES = FixedNames(KnownNames.of(["Zorblax Quentaro"], lambda text: text.encode()))


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP, CAFE))


class _Results:
    """The results as they stand; the real ``ChainResults.one`` has its own test below."""

    def __init__(self) -> None:
        self.held: dict[tuple[UUID, UUID], ChainResult] = {}

    async def one(self, workspace_id: UUID, review_id: UUID) -> ChainResult | None:
        return self.held.get((workspace_id, review_id))


class World:
    """One workspace with an accepted result, a pretend GitHub, and both parts of publishing."""

    def __init__(self, db: Database, chain_id: UUID, task_id: UUID) -> None:
        self.db, self.chain_id, self.task_id = db, chain_id, task_id
        self.now = NOW
        self.github = GitHubWorld()
        self.hello = _Hello(signed=NOW)
        self.sealer = _Sealer()
        self.results = _Results()
        self.names: FixedNames | None = NAMES
        self.on = True
        self.standby = False
        self.control = PublisherControl(
            db, TENANT, host=self.github.client(), sealer=self.sealer, passkeys=self.hello, clock=self.clock
        )
        self.publishing = self.make()

    def clock(self) -> datetime:
        return self.now

    def make(self, **changes: Any) -> Publishing:
        async def switched_on() -> bool:
            return self.on

        async def opener(slot: SlotKey) -> SecretStr | None:
            held = await SealedSecrets(self.db.scoped(TENANT, slot.project_id)).get(slot)
            return None if held is None else KEY

        parts: dict[str, Any] = {
            "host": self.github.client(), "results": self.results, "passkeys": self.hello,
            "names": self.names, "no_names": None, "opener": opener, "switched_on": switched_on,
            "standby": lambda: self.standby, "clock": self.clock,
        }  # fmt: skip
        return Publishing(self.db, TENANT, **{**parts, **changes})

    async def result(
        self, *answers: Finding, decision: ResultDecision | None = ResultDecision.ACCEPTED, **changes: Any
    ) -> UUID:
        """A decided result, in the database and as the policy reads it."""
        review = ChainReview(
            uuid4(), self.chain_id, uuid4(), self.task_id, NOW, ReviewVerdict.READY, "Fine.", untrusted=False
        )
        reviews = ChainReviews(self.db.scoped(TENANT, SHOP))
        assert await reviews.add(review)
        if decision is not None:
            assert await reviews.decide(review.review_id, decision, by=OWNER.actor, at=NOW)
        review = replace(review, decision=decision, untrusted=changes.pop("untrusted", False))
        held = ChainResult(
            review, "Morning news", answers or (ARTICLE,), changes.pop("tainted", False), **changes
        )
        self.results.held[SHOP, review.review_id] = held
        return review.review_id

    async def connect(
        self, workspace: UUID = SHOP, principal: Principal = OWNER, **changes: Any
    ) -> PublisherCode:
        given: dict[str, Any] = {"repo": REPO, "folder": FOLDER, "key": KEY, "credential": SIGNED, **changes}
        return (await self.control.connect(workspace, principal=principal, **given)).code

    async def shown(self, review_id: UUID, principal: Principal = ADMIN) -> Preview:
        found = await self.publishing.preview(SHOP, review_id, principal)
        assert isinstance(found, Preview), found
        return found

    async def why_not(self, review_id: UUID, principal: Principal = ADMIN) -> str:
        found = await self.publishing.preview(SHOP, review_id, principal)
        assert isinstance(found, NotNow), found
        assert found.says.endswith((".", ")"))
        return found.code

    async def publish(self, review_id: UUID, principal: Principal = ADMIN) -> tuple[str, str | None]:
        digest = (await self.shown(review_id)).plan.digest
        done = await self.publishing.publish(SHOP, review_id, digest, SIGNED, principal=principal)
        return done.code, done.pull_url

    async def states(self) -> list[tuple[str, str | None]]:
        return [(r.state, r.code) for r in await Publications(self.db.scoped(TENANT, SHOP)).recent()]

    async def audited(self, prefix: str = "publish.") -> list[tuple[str, str]]:
        rows = await AuditRows(self.db.scoped(TENANT)).all_rows()
        return [(r.action, r.reason_code) for r in rows if r.action.startswith(prefix)]


@asynccontextmanager
async def world(test_db: ScratchDb, tmp_path: Path, *, connected: bool = True) -> AsyncIterator[World]:
    async with open_db(test_db.app_url) as db:
        here = World(db, *await _finished_run(db, tmp_path))
        if connected:
            assert await here.connect() is PublisherCode.DONE
            here.github.seen.clear()
        yield here


def scenario(
    test_db: ScratchDb, tmp_path: Path, use: Callable[[World], Awaitable[None]], **how: bool
) -> None:
    async def body() -> None:
        async with world(test_db, tmp_path, **how) as here:
            await use(here)

    run(body())


class NoPasskeys(_Hello):
    """Nobody has a passkey here."""

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        raise PasskeyError("passkey.none")


# ---- the set-up


def test_the_owner_connects_a_proven_key_sealed_in_its_own_slot(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        before = await w.control.view(SHOP, OWNER)
        assert (before.row, before.may_connect, before.may_disconnect) == (None, True, True)
        typed = {"repo": REPO, "folder": " /content/blog/ "}
        options = await w.control.connect_options(SHOP, **typed, principal=OWNER, key=KEY)
        assert options == {"challenge": "x"}
        assert await w.connect(repo=f" {REPO} ", folder="/content/blog/") is PublisherCode.DONE
        assert set(w.hello.purposes) == {connect_purpose(SHOP, REPO, FOLDER, KEY)}
        assert w.github.wrote() == []  # proven with empty bodies only
        view = await w.control.view(SHOP, ADMIN)
        assert view.row is not None
        assert (view.row.repo, view.row.folder, view.row.status, view.row.base) == (
            REPO,
            FOLDER,
            "live",
            "main",
        )
        assert (view.row.public, view.row.protection) == (False, Protection.NONE)
        assert (view.may_connect, view.may_disconnect) == (False, True)
        assert view.key_ends == datetime(2027, 3, 1, tzinfo=UTC)
        [(slot, raw, access)] = w.sealer.sealed
        assert (slot, raw, access) == (
            SlotKey(TENANT, SHOP, CONNECTOR, "token", "production"), KEY.get_secret_value(), "read_write",
        )  # fmt: skip
        assert await w.audited("publisher.") == [("publisher.connect", "publisher.done")]
        assert (await w.control.view(CAFE, OWNER)).row is None  # the project next door sees none of it
        # A new key, repository or folder takes the old one's place.
        w.github.protected = True
        assert await w.connect(folder="posts") is PublisherCode.DONE
        again = (await w.control.view(SHOP, OWNER)).row
        assert again is not None
        assert (again.folder, again.protection) == ("posts", Protection.SOME_RULES)

    scenario(test_db, tmp_path, use, connected=False)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"principal": ADMIN}, PublisherCode.NOT_ALLOWED),
        ({"principal": BOARD}, PublisherCode.NOT_ALLOWED),
        ({"credential": None}, PublisherCode.NEEDS_PASSKEY),
        ({"repo": "website"}, PublisherCode.BAD_REPO),
        ({"repo": "corner-shop/.."}, PublisherCode.BAD_REPO),
        ({"folder": ".github/workflows"}, PublisherCode.BAD_FOLDER),
        ({"key": SecretStr("ghp_" + "a" * 36)}, PublisherCode.CLASSIC_KEY),
        ({"key": SecretStr("a" * 40)}, PublisherCode.CLASSIC_KEY),
        ({"key": SecretStr("github_pat_short")}, PublisherCode.BAD_KEY),
    ],
)
def test_what_cannot_be_connected_is_refused_before_github_is_asked(
    test_db: ScratchDb, tmp_path: Path, changes: dict[str, Any], code: PublisherCode
) -> None:
    async def use(w: World) -> None:
        assert await w.connect(**changes) is code
        assert (w.github.seen, w.sealer.sealed) == ([], [])
        assert (await w.control.view(SHOP, OWNER)).row is None
        if code is PublisherCode.NEEDS_PASSKEY:
            return
        assert await w.audited("publisher.") == [("publisher.connect", code.value)]
        given: dict[str, Any] = {"repo": REPO, "folder": FOLDER, "key": KEY, "principal": OWNER, **changes}
        with pytest.raises(PasskeyError) as caught:
            await w.control.connect_options(SHOP, **given)
        assert caught.value.code == code.value

    scenario(test_db, tmp_path, use, connected=False)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"writes": frozenset({"pulls"})}, PublisherCode.NEEDS_CONTENTS),
        ({"writes": frozenset({"git/blobs", "pulls", "keys"})}, PublisherCode.KEY_TOO_WIDE),
        ({"archived": True}, PublisherCode.REPO_ARCHIVED),
        ({"instead": {"GET": unreachable}}, PublisherCode.UNREACHABLE),
    ],
)
def test_a_key_github_does_not_show_to_be_right_is_never_stored(
    test_db: ScratchDb, tmp_path: Path, change: dict[str, Any], code: PublisherCode
) -> None:
    async def use(w: World) -> None:
        for name, value in change.items():
            setattr(w.github, name, value)
        assert await w.connect() is code
        assert w.sealer.sealed == []
        assert (await w.control.view(SHOP, OWNER)).row is None

    scenario(test_db, tmp_path, use, connected=False)


def test_a_passkey_that_did_not_sign_this_or_is_old_connects_nothing(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        for signed in (None, NOW - timedelta(hours=1)):
            w.hello.signed = signed
            assert await w.connect() is PublisherCode.PASSKEY_FAILED
        assert w.github.seen == []
        for _ in range(3):
            await w.connect()
        assert await w.connect() is PublisherCode.RATE_LIMITED
        bare = PublisherControl(w.db, TENANT, host=w.github.client(), sealer=None, passkeys=None,
                                clock=w.clock)  # fmt: skip
        with pytest.raises(PasskeyError, match="no_vault"):
            await bare.connect_options(SHOP, repo=REPO, folder=FOLDER, key=KEY, principal=OWNER)
        done = await bare.connect(SHOP, repo=REPO, folder=FOLDER, key=KEY, credential=SIGNED, principal=OWNER)
        assert (done.code, done.says) == (PublisherCode.NO_VAULT, PUBLISHER_SAYS[PublisherCode.NO_VAULT])

    scenario(test_db, tmp_path, use, connected=False)


def test_only_the_owner_changes_the_folder_with_a_passkey_on_exactly_it(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        async def change(
            folder: str, principal: Principal = OWNER, signed: dict[str, object] | None = SIGNED
        ) -> str:
            done = await w.control.set_folder(SHOP, folder=folder, credential=signed, principal=principal)
            return done.code.value

        assert await change("posts", ADMIN) == "publisher.not_allowed"
        assert await change("../x") == "publisher.bad_folder"
        assert await change("posts", signed=None) == "publisher.needs_passkey"
        with pytest.raises(PasskeyError, match="bad_folder"):
            await w.control.folder_options(SHOP, folder="", principal=OWNER)
        await w.control.folder_options(SHOP, folder="posts", principal=OWNER)
        assert w.hello.purposes[-1] == folder_purpose(SHOP, REPO, "posts")
        w.hello.signed = None
        assert await change("posts") == "publisher.passkey_failed"
        w.hello.signed = NOW
        assert await change("posts/") == "publisher.done"
        assert w.hello.purposes[-1] == folder_purpose(SHOP, REPO, "posts")
        row = (await w.control.view(SHOP, OWNER)).row
        assert row is not None
        assert row.folder == "posts"
        bare = PublisherControl(
            w.db, TENANT, host=w.github.client(), sealer=None, passkeys=None, clock=w.clock
        )
        with pytest.raises(PasskeyError, match="no_vault"):
            await bare.folder_options(SHOP, folder="x", principal=OWNER)
        assert (await bare.set_folder(SHOP, folder="x", credential=SIGNED, principal=OWNER)).code.value == (
            "publisher.no_vault"
        )
        # Disconnected between the check and the change: nothing is written.
        real = w.hello.step_up

        async def slow(purpose: str, answer: dict[str, object], *, by: object) -> datetime | None:
            await w.control.disconnect(SHOP, principal=OWNER)
            return await real(purpose, answer, by=by)

        w.hello.step_up = slow  # type: ignore[method-assign]
        assert await change("late") == "publisher.not_connected"

    scenario(test_db, tmp_path, use)


def test_disconnecting_is_one_click_deletes_the_key_and_stops_publishing(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        assert (await w.control.disconnect(SHOP, principal=MEMBER)).code is PublisherCode.NOT_ALLOWED
        assert (await w.control.disconnect(SHOP, principal=ADMIN)).code is PublisherCode.DONE
        assert (await w.control.disconnect(SHOP, principal=ADMIN)).code is PublisherCode.NOT_CONNECTED
        slot = SlotKey(TENANT, SHOP, CONNECTOR, "token", "production")
        assert await SealedSecrets(w.db.scoped(TENANT, SHOP)).get(slot) is None
        view = await w.control.view(SHOP, OWNER)
        assert view.row is not None
        assert (view.row.status, view.key_ends) == ("disconnected", None)
        assert await w.why_not(review) == "publish.not_connected"
        assert (await w.control.set_folder(SHOP, folder="x", credential=SIGNED, principal=OWNER)).code is (
            PublisherCode.NOT_CONNECTED
        )
        assert await w.connect() is PublisherCode.DONE  # and it can be connected again

    scenario(test_db, tmp_path, use)


def test_archiving_a_project_deletes_the_key_and_says_disconnected(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        change = StateChange(OWNER.actor, NOW, datetime.now(UTC) - timedelta(minutes=1))
        assert await WorkspaceLifecycle(w.db.scoped(TENANT, SHOP)).archive(change) is not None
        row = await Publishers(w.db.scoped(TENANT, SHOP)).get()
        assert row is not None
        assert (row.status, row.changed_by) == ("disconnected", OWNER.actor)

    scenario(test_db, tmp_path, use)


# ---- what is shown is what is signed is what is sent


def test_an_accepted_result_becomes_one_pull_request_with_exactly_the_file_shown(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        w.github.private = False
        w.github.rules = [{"type": "pull_request"}]
        review = await w.result()
        shown = await w.shown(review)
        plan = shown.plan
        assert plan.text == (
            '---\ntitle: "Garden tips"\ndate: 2026-12-23\n---\n\nWater early. See https://example.com/water.\n'
        )
        assert (plan.path, plan.repo, plan.public, plan.base) == (PATH, REPO, True, "main")
        assert (shown.title, shown.links) == ("Garden tips", ("https://example.com/water",))
        assert (shown.outside_text, shown.protection) == (False, Protection.PULL_REQUEST)
        kept = (await w.control.view(SHOP, OWNER)).row  # the set-up shows what GitHub just said
        assert kept is not None
        assert (kept.public, kept.protection) == (True, Protection.PULL_REQUEST)
        assert await w.publishing.options(SHOP, review, plan.digest, ADMIN) == {"challenge": "x"}
        done = await w.publishing.publish(SHOP, review, plan.digest, SIGNED, principal=ADMIN)
        assert (done.code, done.says) == ("publish.opened", SAYS[PublishCode.OPENED])
        assert done.pull_url == f"https://github.com/{REPO}/pull/7"  # ours, not the address GitHub sent
        assert w.hello.purposes[-2:] == [publish_purpose(SHOP, plan)] * 2
        [row] = await Publications(w.db.scoped(TENANT, SHOP)).recent()
        assert row.branch == branch_name(row.publication_id)
        assert w.github.branches[row.branch][PATH] == plan.content
        assert row.file_hash == hashlib.sha256(plan.content).hexdigest()
        assert (row.state, row.pull_number, row.approved_by) == ("opened", 7, ADMIN.user_id)
        assert w.github.wrote() == ["POST git/refs", f"PUT contents/{PATH}", "POST pulls"]
        assert list(w.github.branches["main"]) == ["README.md"]  # the default branch is untouched
        sent = str([body for _, _, body in w.github.seen if body])
        assert "Garden" not in sent  # the agent's title is in the file only, never where GitHub acts on it
        [view] = await w.publishing.listed(SHOP)
        assert (view.pull_url, view.says, view.path) == (done.pull_url, done.says, PATH)
        assert await w.publishing.listed(CAFE) == ()
        assert await w.audited() == [
            ("publish.approved", "publish.approved"),
            ("publish.opened", "publish.opened"),
        ]
        entries = [
            r for r in await AuditRows(w.db.scoped(TENANT)).all_rows() if r.action.startswith("publish")
        ]
        assert not any(word in str(entries) for word in ("Garden", "garden", "Water early", REPO, FOLDER))
        # Once: the same result again is refused.
        assert await w.why_not(review) == "publish.already_published"

    scenario(test_db, tmp_path, use)


def test_what_only_an_editor_needs_is_left_out_before_it_is_shown_and_signed(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        text = "Water early [1]. See [1] too.\n\nClaims and sources:\n- Early water lasts [1]."
        body = with_notes(text, ["A note."], 1_000)
        review = await w.result(ARTICLE.model_copy(update={"body": body}))
        shown = await w.shown(review)
        assert (
            shown.plan.text
            == '---\ntitle: "Garden tips"\ndate: 2026-12-23\n---\n\nWater early. See [1] too.\n'
        )
        assert shown.left_out[0].startswith(MARKS_OUT)
        assert shown.left_out[1:] == (CLAIMS_OUT, NOTES_OUT)
        assert shown.still_in == ("Water early. See [1] too.",)
        done = await w.publishing.publish(SHOP, review, shown.plan.digest, SIGNED, principal=ADMIN)
        assert done.code == "publish.opened"
        [row] = await Publications(w.db.scoped(TENANT, SHOP)).recent()
        assert w.github.branches[row.branch][PATH] == shown.plan.content  # the very bytes that were shown

    scenario(test_db, tmp_path, use)


def test_what_changed_after_the_preview_is_refused(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest

        async def now_refused(expected: str = "publish.changed") -> None:
            done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
            assert (done.code, done.pull_url) == (expected, None)
            found = await w.publishing.options(SHOP, review, digest, ADMIN)
            assert isinstance(found, NotNow)
            assert found.code == expected

        w.github.private = False  # private when shown, public now
        await now_refused()
        w.github.private = True
        w.github.base, w.github.branches["trunk"] = "trunk", {}
        await now_refused()
        w.github.base = "main"
        w.now = NOW + timedelta(days=1)
        await now_refused()
        w.now = NOW
        held = w.results.held[SHOP, review]
        w.results.held[SHOP, review] = replace(
            held, answers=(ARTICLE.model_copy(update={"body": "Other words."}),)
        )
        await now_refused()
        w.results.held[SHOP, review] = held
        assert (
            await w.control.set_folder(SHOP, folder="posts", credential=SIGNED, principal=OWNER)
        ).code.value == ("publisher.done")
        await now_refused()
        done = await w.publishing.publish(SHOP, review, "not a digest", SIGNED, principal=ADMIN)
        assert done.code == "publish.changed"
        assert w.github.wrote() == []
        assert await w.states() == []

    scenario(test_db, tmp_path, use)


def test_the_digest_covers_everything_a_person_approves() -> None:
    plan = FilePlan(uuid4(), REPO, False, "main", PATH, "text\n")
    others = [
        replace(plan, review_id=uuid4()), replace(plan, repo="corner-shop/other"), replace(plan, public=True),
        replace(plan, base="trunk"), replace(plan, path="content/blog/x.md"), replace(plan, text="text"),
    ]  # fmt: skip
    assert len({plan.digest, *(o.digest for o in others)}) == 7
    assert publish_purpose(SHOP, plan) == f"step:publish:{SHOP}:{plan.review_id}:{plan.digest}"
    assert "text" not in repr(plan)


# ---- who, what, and the brakes


def test_only_an_owner_or_admin_may_publish_and_never_a_system(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        for who in (MEMBER, VIEWER, BOARD, Principal.system(Role.AI_OPERATOR)):
            assert not w.publishing.may_publish(who)
            assert await w.why_not(review, who) == "publish.not_allowed"
            done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=who)
            assert done.code == "publish.not_allowed"
        assert w.publishing.may_publish(OWNER)
        for signed in (None, NOW - timedelta(minutes=16)):
            w.hello.signed = signed
            done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=OWNER)
            assert done.code == "publish.passkey_failed"
        assert (w.github.wrote(), await w.states()) == ([], [])
        bare = w.make(passkeys=None)
        found = await bare.options(SHOP, review, digest, OWNER)
        assert isinstance(found, NotNow)
        assert found.code == "publish.no_vault"
        assert (await bare.publish(SHOP, review, digest, SIGNED, principal=OWNER)).code == "publish.no_vault"

    scenario(test_db, tmp_path, use)


def test_without_a_signature_the_page_is_asked_for_one(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        done = await w.publishing.publish(SHOP, review, digest, None, principal=ADMIN)
        assert done.code == "publish.needs_passkey"
        found = await w.make(passkeys=NoPasskeys()).options(SHOP, review, digest, ADMIN)
        assert isinstance(found, NotNow)
        assert found.code == "publish.no_vault"

    scenario(test_db, tmp_path, use)


def test_only_an_accepted_result_without_customer_words_is_ever_published(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        assert await w.why_not(uuid4()) == "publish.unknown_result"
        assert await w.why_not(await w.result(decision=None)) == "publish.not_accepted"
        assert await w.why_not(await w.result(decision=ResultDecision.SET_ASIDE)) == "publish.not_accepted"
        assert await w.why_not(await w.result(tainted=True)) == "publish.customer_words"
        tagged = ARTICLE.model_copy(update={"data_class": DataClass.CUSTOMER_PII})
        assert await w.why_not(await w.result(tagged)) == "publish.customer_words"

        async def with_body(body: str) -> str:
            return await w.why_not(await w.result(ARTICLE.model_copy(update={"body": body})))

        assert await with_body("<script>x</script>") == "publish.html"
        assert await with_body("Thanks to Zorblax Quentaro.") == "publish.leak_check_failed"
        assert (
            await with_body("Call +44 20 7946 0958.") == "publish.leak_check_failed"
        )  # a number kept for fiction
        assert await with_body("Key sk_live_" + "4" * 24) == "publish.leak_check_failed"
        w.publishing = w.make(names=None)
        assert await w.why_not(await w.result()) == "publish.names_check_off"
        empty = FixedNames(KnownNames.of([], lambda text: text.encode()))
        w.publishing = w.make(names=empty)
        assert (
            await w.why_not(await w.result()) == "publish.names_check_off"
        )  # empty, and nobody confirmed it
        assert w.github.wrote() == []

    scenario(test_db, tmp_path, use)


@pytest.mark.parametrize(
    ("untrusted", "own", "warned"),
    [(False, None, False), (True, None, True), (None, None, True), (False, True, True)],
)
def test_outside_text_or_not_knowing_is_said_and_blocks_nobody(
    test_db: ScratchDb, tmp_path: Path, untrusted: bool | None, own: bool | None, warned: bool
) -> None:
    async def use(w: World) -> None:
        fix = (
            None
            if own is None
            else BoardFix(uuid4(), NOW, NOW, "Board title", "Board text.", read_outside=own)
        )
        review = await w.result(untrusted=untrusted, own=fix)
        shown = await w.shown(review)
        assert shown.outside_text is warned
        assert ("Board text." in shown.plan.text) is (
            own is not None
        )  # the final version, wherever it is from
        assert (await w.publish(review))[0] == "publish.opened"
        [row] = await Publications(w.db.scoped(TENANT, SHOP)).recent()
        assert row.untrusted is warned

    scenario(test_db, tmp_path, use)


def test_every_brake_stops_it_before_and_after_the_preview(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        switches = KillSwitchRows(w.db.scoped(TENANT))

        async def switch(scope: SwitchScope, ref: str, *, engaged: bool) -> None:
            await switches.set(scope, ref, engaged=engaged, changed_by=OWNER.actor, changed_at=NOW)

        async def stopped(code: str) -> None:
            assert await w.why_not(review) == code
            done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
            assert done.code == code

        await switch(SwitchScope.ALL, "", engaged=True)
        await stopped("publish.stop_all")
        await switch(SwitchScope.ALL, "", engaged=False)
        await switch(SwitchScope.PROJECT, str(SHOP), engaged=True)
        await stopped("publish.workspace_frozen")
        await switch(SwitchScope.PROJECT, str(SHOP), engaged=False)
        w.on = False
        await stopped("publish.switched_off")
        w.on = True
        w.standby = True
        await stopped("publish.standby")
        w.standby = False
        # Pressed while the person was signing: the last look before the first write catches it.
        real = w.hello.step_up

        async def slow(purpose: str, answer: dict[str, object], *, by: object) -> datetime | None:
            await switch(SwitchScope.ALL, "", engaged=True)
            return await real(purpose, answer, by=by)

        w.hello.step_up = slow  # type: ignore[method-assign]
        done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        assert done.code == "publish.stop_all"
        assert (w.github.wrote(), await w.states()) == ([], [])
        assert {a for a, _ in await w.audited()} == {"publish.refused"}

    scenario(test_db, tmp_path, use)


async def _disconnect(w: World) -> None:
    await w.control.disconnect(SHOP, principal=OWNER)


async def _other_folder(w: World) -> None:
    await w.control.set_folder(SHOP, folder="posts", credential=SIGNED, principal=OWNER)


async def _other_key(w: World) -> None:
    w.now += timedelta(seconds=1)
    assert await w.connect() is PublisherCode.DONE


async def _switch_off(w: World) -> None:
    w.on = False


async def _standby(w: World) -> None:
    w.standby = True


@pytest.mark.parametrize("meanwhile", [_disconnect, _other_folder, _other_key, _switch_off, _standby])
@pytest.mark.parametrize("after", [1, 2])
def test_a_brake_or_a_changed_publisher_between_the_writes_ends_it_there(
    test_db: ScratchDb, tmp_path: Path, meanwhile: Callable[[World], Awaitable[None]], after: int
) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        client = w.github.client()
        real: Any = {1: client.make_branch, 2: client.add_file}[after]

        async def then(*given: Any) -> Any:
            step = await real(*given)
            w.now += timedelta(seconds=1)
            await meanwhile(w)
            return step

        setattr(client, {1: "make_branch", 2: "add_file"}[after], then)
        w.publishing = w.make(host=client)
        w.github.seen.clear()
        done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        assert (done.code, done.pull_url) == ("publish.stopped_halfway", None)
        assert len(w.github.wrote()) == after
        assert w.github.pulls == []
        assert await w.states() == [("failed", "publish.stopped_halfway")]

    scenario(test_db, tmp_path, use)


def test_github_unreachable_moved_or_already_holding_the_file_is_said(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        w.github.instead["GET"] = unreachable
        assert await w.why_not(review) == "publish.unreachable"
        w.github.instead["GET"] = answers(401)
        assert await w.why_not(review) == "publisher.key_refused"
        del w.github.instead["GET"]
        w.github.instead["GET contents"] = answers(500)
        assert await w.why_not(review) == "publish.unreachable"
        del w.github.instead["GET contents"]
        w.github.branches["main"][PATH] = b"theirs"
        assert await w.why_not(review) == "publish.path_taken"

        async def gone(_: SlotKey) -> SecretStr | None:
            return None

        w.publishing = w.make(opener=gone)
        assert await w.why_not(review) == "publish.not_connected"

    scenario(test_db, tmp_path, use)


# ---- at most once


@pytest.mark.parametrize(
    ("where", "how", "state", "code", "writes"),
    [
        ("POST git/refs", unreachable, "failed", "publish.not_sent", 1),
        ("POST git/refs", answers(403), "failed", "publish.key_refused", 1),
        ("POST git/refs", answers(422), "failed", "publish.branch_refused", 1),
        ("POST git/refs", lost, "maybe", "publish.no_answer", 1),
        ("PUT contents", answers(422), "failed", "publish.file_refused", 2),
        ("PUT contents", unreachable, "failed", "publish.file_refused", 2),
        ("PUT contents", answers(502), "maybe", "publish.no_answer", 2),
        ("POST pulls", answers(403), "failed", "publish.pull_refused", 3),
        ("POST pulls", lost, "maybe", "publish.no_answer", 3),
        ("POST pulls", answers(201, {}), "maybe", "publish.no_answer", 3),
    ],
)
def test_each_write_is_tried_once_and_the_first_not_done_ends_it(
    test_db: ScratchDb, tmp_path: Path, where: str, how: Any, state: str, code: str, writes: int
) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        w.github.instead[where] = how
        done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        assert (done.code, done.pull_url) == (code, None)
        assert await w.states() == [(state, code)]
        assert len(w.github.wrote()) == writes
        ended = {"failed": "publish.failed", "maybe": "publish.unclear"}[state]
        assert await w.audited() == [("publish.approved", "publish.approved"), (ended, code)]
        # A failed one may be tried again, as a new publication; a maybe never is.
        del w.github.instead[where]
        if state == "maybe":
            assert await w.why_not(review) == "publish.already_published"
        else:
            assert (await w.publish(review))[0] == "publish.opened"
            assert len({r.branch for r in await Publications(w.db.scoped(TENANT, SHOP)).recent()}) == 2

    scenario(test_db, tmp_path, use)


def test_two_presses_at_once_publish_once(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        real = w.hello.step_up

        async def meanwhile(purpose: str, answer: dict[str, object], *, by: object) -> datetime | None:
            w.hello.step_up = real  # type: ignore[method-assign]
            other = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=OWNER)
            assert other.code == "publish.opened"
            return await real(purpose, answer, by=by)

        w.hello.step_up = meanwhile  # type: ignore[method-assign]
        done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        assert done.code == "publish.already_published"
        assert len(w.github.pulls) == 1

    scenario(test_db, tmp_path, use)


def test_a_folder_changed_while_signing_publishes_nothing(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        real = w.hello.step_up

        async def meanwhile(purpose: str, answer: dict[str, object], *, by: object) -> datetime | None:
            w.hello.step_up = real  # type: ignore[method-assign]
            await w.control.set_folder(SHOP, folder="posts", credential=SIGNED, principal=OWNER)
            return await real(purpose, answer, by=by)

        w.hello.step_up = meanwhile  # type: ignore[method-assign]
        done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        assert done.code == "publish.not_connected"
        assert w.github.wrote() == []

    scenario(test_db, tmp_path, use)


def test_five_a_day_per_project_counted_under_the_lock_too(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        def article(n: int) -> Finding:
            return ARTICLE.model_copy(update={"title": f"Tip number {n}"})

        for n in range(4):
            assert (await w.publish(await w.result(article(n))))[0] == "publish.opened"
        fifth, sixth = await w.result(article(5)), await w.result(article(6))
        digest = (await w.shown(sixth)).plan.digest
        real = w.hello.step_up

        async def meanwhile(purpose: str, answer: dict[str, object], *, by: object) -> datetime | None:
            w.hello.step_up = real  # type: ignore[method-assign]
            assert (await w.publish(fifth))[0] == "publish.opened"
            return await real(purpose, answer, by=by)

        w.hello.step_up = meanwhile  # type: ignore[method-assign]
        done = await w.publishing.publish(SHOP, sixth, digest, SIGNED, principal=ADMIN)
        assert done.code == "publish.daily_cap"
        assert await w.why_not(sixth) == "publish.daily_cap"
        w.now = w.hello.signed = NOW + timedelta(days=1, minutes=1)
        assert (await w.publish(sixth))[0] == "publish.opened"
        assert len(w.github.pulls) == 6

    scenario(test_db, tmp_path, use)


# ---- settling what is not clear


@pytest.mark.parametrize(
    ("branch", "pull", "state", "code"),
    [
        (True, True, "opened", "publish.found"),
        (True, False, "failed", "publish.branch_only"),
        (False, False, "failed", "publish.not_found"),
    ],
)
def test_a_maybe_is_settled_by_looking_for_our_own_branch(
    test_db: ScratchDb, tmp_path: Path, branch: bool, pull: bool, state: str, code: str
) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        w.github.instead["POST git/refs"] = lost
        await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        [row] = await Publications(w.db.scoped(TENANT, SHOP)).recent()
        if branch:
            w.github.branches[row.branch] = {}
        if pull:
            w.github.pulls.append(w.github.pull(row.branch, "main", 12))
        assert await w.publishing.settle(SHOP) == 0  # too soon: it may still be on its way
        w.now = NOW + timedelta(minutes=4)
        w.github.instead["GET pulls"] = answers(500)
        assert await w.publishing.settle(SHOP) == 0  # GitHub does not show enough to be sure
        w.github.instead["GET pulls"] = lost
        assert await w.publishing.settle(SHOP) == 0
        del w.github.instead["GET pulls"]
        w.on = False
        assert await w.publishing.settle(SHOP) == 0  # the brakes hold the look too
        w.on = True
        w.github.seen.clear()
        assert await w.publishing.settle(SHOP) == 1
        assert w.github.wrote() == []
        assert await w.states() == [(state, code)]
        [view] = await w.publishing.listed(SHOP)
        assert view.pull_url == (f"https://github.com/{REPO}/pull/12" if pull else None)
        assert await w.publishing.settle(SHOP) == 0  # once
        [entry] = [r for r in await AuditRows(w.db.scoped(TENANT)).all_rows() if r.reason_code == code]
        assert (entry.actor, entry.details["settled"]) == ("system:publisher", True)

    scenario(test_db, tmp_path, use)


def test_one_a_stop_cut_off_is_settled_later_and_never_for_another_repository(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest

        def cut_off() -> Any:
            raise RuntimeError("the server stopped")

        w.github.instead["PUT contents"] = cut_off
        with pytest.raises(RuntimeError):
            await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        assert await w.states() == [("sending", None)]
        [view] = await w.publishing.listed(SHOP)
        assert view.says == "Being published now."
        w.now = NOW + timedelta(minutes=5)
        assert await w.publishing.settle(SHOP) == 0  # still counts as being sent
        w.now = NOW + timedelta(minutes=11)
        await w.control.disconnect(SHOP, principal=OWNER)
        assert await w.publishing.settle(SHOP) == 0  # no key to look with
        other = "corner-shop/other"
        async with w.db.scoped(TENANT, SHOP).connection() as conn:
            await conn.execute("UPDATE agentzaaheen.publishers SET repo = $1, status = 'live'", other)
        await SealedSecrets(w.db.scoped(TENANT, SHOP)).put(_sealed())
        assert await w.publishing.settle(SHOP) == 0  # another repository: its key says nothing of ours
        async with w.db.scoped(TENANT, SHOP).connection() as conn:
            await conn.execute("UPDATE agentzaaheen.publishers SET repo = $1", REPO)
        assert await w.publishing.settle(SHOP) == 1
        assert await w.states() == [("failed", "publish.branch_only")]

    scenario(test_db, tmp_path, use)


def _sealed(workspace: UUID = SHOP, connector: str = CONNECTOR) -> SealedRow:
    slot = SlotKey(TENANT, workspace, connector, "token", "production")
    return SealedRow(slot, 1, "test-key", b"w" * 60, b"c" * 40, None, "read_write")


async def _maybe(w: World, title: str = "Garden tips") -> tuple[UUID, PublicationRow]:
    """A result whose first write got no answer, and its row."""
    review = await w.result(ARTICLE.model_copy(update={"title": title}))
    digest = (await w.shown(review)).plan.digest
    w.github.instead["POST git/refs"] = lost
    await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
    del w.github.instead["POST git/refs"]
    rows = await Publications(w.db.scoped(TENANT, SHOP)).recent()
    return review, next(r for r in rows if r.review_id == review)


@pytest.mark.parametrize("how", ["default branch renamed", "retargeted by a person"])
def test_our_pull_request_is_found_whatever_it_merges_into_now(
    test_db: ScratchDb, tmp_path: Path, how: str
) -> None:
    async def use(w: World) -> None:
        review, row = await _maybe(w)
        w.github.branches[row.branch] = {}
        w.github.pulls.append(w.github.pull(row.branch, "trunk", 12))
        if how == "default branch renamed":
            w.github.base, w.github.branches["trunk"] = "trunk", w.github.branches.pop("main")
        w.now = NOW + timedelta(minutes=4)
        assert await w.publishing.settle(SHOP) == 1
        assert await w.states() == [("opened", "publish.found")]
        assert await w.why_not(review) == "publish.already_published"  # so never a second one

    scenario(test_db, tmp_path, use)


def test_one_whose_repository_was_renamed_is_closed_by_a_person_with_their_passkey(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        review, row = await _maybe(w)
        w.github.full_name = "corner-shop/new-name"
        w.now = NOW + timedelta(minutes=9)
        assert await w.publishing.settle(SHOP) == 0

        async def close(who: Principal = ADMIN, signed: dict[str, object] | None = SIGNED) -> str:
            return (await w.publishing.close(SHOP, row.publication_id, signed, principal=who)).code

        [view] = await w.publishing.listed(SHOP)
        assert (view.may_close, view.branch) == (False, row.branch)
        assert await close() == "publish.too_soon_to_close"
        w.now = w.hello.signed = NOW + timedelta(minutes=10)
        [view] = await w.publishing.listed(SHOP)
        assert view.may_close
        assert await close(MEMBER) == await close(BOARD) == "publish.not_allowed"
        assert await close(signed=None) == "publish.close_not_signed"
        w.hello.signed = None
        assert await close() == "publish.close_not_signed"
        w.hello.signed = w.now
        found = await w.publishing.close_options(SHOP, row.publication_id, MEMBER)
        assert isinstance(found, NotNow)
        assert await w.publishing.close_options(SHOP, row.publication_id, ADMIN) == {"challenge": "x"}
        assert w.hello.purposes[-1] == close_purpose(SHOP, row.publication_id)
        for passkeys in (None, NoPasskeys()):
            other = w.make(passkeys=passkeys)
            refused = await other.close_options(SHOP, row.publication_id, ADMIN)
            assert isinstance(refused, NotNow)
            assert refused.code == "publish.no_vault"
        bare = await w.make(passkeys=None).close(SHOP, row.publication_id, SIGNED, principal=ADMIN)
        assert bare.code == "publish.no_vault"
        w.github.seen.clear()
        assert await close() == "publish.closed_by_a_person"
        assert w.github.wrote() == []
        assert await w.states() == [("failed", "publish.closed_by_a_person")]
        assert await close() == "publish.not_waiting"
        assert (await w.publishing.close(CAFE, row.publication_id, SIGNED, principal=ADMIN)).code == (
            "publish.not_waiting"
        )
        assert ("publish.closed", "publish.closed_by_a_person") in await w.audited()
        assert ("publish.close_refused", "publish.not_allowed") in await w.audited()
        w.github.full_name = REPO
        assert (await w.publish(review))[0] == "publish.opened"  # and the result can be published again

    scenario(test_db, tmp_path, use)


def test_what_github_shows_wins_over_a_person_closing_it(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        _, row = await _maybe(w)
        w.github.branches[row.branch] = {}
        w.github.pulls.append(w.github.pull(row.branch, "main", 12))
        w.now = w.hello.signed = NOW + timedelta(minutes=11)
        done = await w.publishing.close(SHOP, row.publication_id, SIGNED, principal=OWNER)
        assert done.code == "publish.not_waiting"
        assert await w.states() == [("opened", "publish.found")]

    scenario(test_db, tmp_path, use)


async def _close(w: World, row: PublicationRow, who: Principal = ADMIN) -> str:
    return (await w.publishing.close(SHOP, row.publication_id, SIGNED, principal=who)).code


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"instead": {"GET": answers(500)}}, "publish.close_not_clear"),
        ({"instead": {"GET": lost}}, "publish.close_not_clear"),
        ({"instead": {"GET": answers(401)}}, "publish.close_not_clear"),  # the key, not the repository
        ({"instead": {"GET pulls": answers(502)}}, "publish.close_not_clear"),
        ({"instead": {"GET": answers(404)}}, "publish.closed_by_a_person"),
        ({"full_name": "corner-shop/new-name"}, "publish.closed_by_a_person"),
        ({"archived": True, "instead": {"GET pulls": answers(502)}}, "publish.closed_by_a_person"),
        ({"archived": True}, "publish.not_waiting"),  # it can still be read: settled as what it is
    ],
)
def test_while_connected_it_closes_only_when_github_clearly_says_the_repository_is_gone(
    test_db: ScratchDb, tmp_path: Path, change: dict[str, Any], code: str
) -> None:
    async def use(w: World) -> None:
        _, row = await _maybe(w)
        w.now = w.hello.signed = NOW + timedelta(minutes=11)
        for name, value in change.items():
            setattr(w.github, name, value)
        assert await _close(w, row) == code
        ended = {
            "publish.close_not_clear": ("maybe", "publish.no_answer"),
            "publish.closed_by_a_person": ("failed", "publish.closed_by_a_person"),
            "publish.not_waiting": ("failed", "publish.not_found"),
        }
        assert await w.states() == [ended[code]]

    scenario(test_db, tmp_path, use)


@pytest.mark.parametrize("how", ["disconnected", "another repository"])
def test_a_persons_word_is_enough_when_nothing_can_be_looked_up(
    test_db: ScratchDb, tmp_path: Path, how: str
) -> None:
    async def use(w: World) -> None:
        _, row = await _maybe(w)
        await w.control.disconnect(SHOP, principal=OWNER)
        if how == "another repository":
            async with w.db.scoped(TENANT, SHOP).connection() as conn:
                await conn.execute(
                    "UPDATE agentzaaheen.publishers SET repo = 'corner-shop/other', status = 'live'"
                )
        w.now = w.hello.signed = NOW + timedelta(minutes=11)
        w.github.seen.clear()
        assert await _close(w, row) == "publish.closed_by_a_person"
        assert w.github.seen == []

    scenario(test_db, tmp_path, use)


def test_a_connected_publisher_whose_key_cannot_be_opened_closes_nothing(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    async def use(w: World) -> None:
        _, row = await _maybe(w)
        w.now = w.hello.signed = NOW + timedelta(minutes=11)

        async def shut(_: SlotKey) -> SecretStr | None:
            return None

        w.publishing = w.make(opener=shut)
        assert await _close(w, row) == "publish.close_not_clear"

    scenario(test_db, tmp_path, use)


def test_no_brake_lets_one_be_closed_before_or_while_signing(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        _, row = await _maybe(w)
        w.github.full_name = "corner-shop/new-name"
        w.now = w.hello.signed = NOW + timedelta(minutes=11)
        switches = KillSwitchRows(w.db.scoped(TENANT))

        async def engage(scope: SwitchScope, ref: str, *, engaged: bool) -> None:
            await switches.set(scope, ref, engaged=engaged, changed_by=OWNER.actor, changed_at=NOW)

        async def refused(code: str) -> None:
            assert await _close(w, row) == code
            found = await w.publishing.close_options(SHOP, row.publication_id, ADMIN)
            assert isinstance(found, NotNow)
            assert found.code == code

        w.standby = True
        await refused("publish.standby")
        w.standby = False
        w.on = False
        await refused("publish.switched_off")
        w.on = True
        for scope, ref, code in (
            (SwitchScope.ALL, "", "publish.stop_all"),
            (SwitchScope.PROJECT, str(SHOP), "publish.workspace_frozen"),
        ):
            await engage(scope, ref, engaged=True)
            await refused(code)
            await engage(scope, ref, engaged=False)
        real = w.hello.step_up

        async def slow(purpose: str, answer: dict[str, object], *, by: object) -> datetime | None:
            w.standby = True
            return await real(purpose, answer, by=by)

        w.hello.step_up = slow  # type: ignore[method-assign]
        assert await _close(w, row) == "publish.standby"
        assert await w.states() == [("maybe", "publish.no_answer")]

        async def settled_meanwhile(
            purpose: str, answer: dict[str, object], *, by: object
        ) -> datetime | None:
            w.github.full_name = REPO
            assert await w.publishing.settle(SHOP) == 1
            return await real(purpose, answer, by=by)

        w.standby, w.hello.step_up = False, settled_meanwhile  # type: ignore[method-assign]
        assert await _close(w, row) == "publish.not_waiting"

    scenario(test_db, tmp_path, use)


async def _end(w: World, state: Literal["opened", "failed"], number: int | None = None) -> None:
    """The one row being sent ends elsewhere, while its send is still held up."""
    rows = Publications(w.db.scoped(TENANT, SHOP))
    [row] = await rows.recent()
    code = "publish.found" if state == "opened" else "publish.closed_by_a_person"
    assert await rows.settle(row.publication_id, state, code=code, pull_number=number, at=NOW,
                             audit=Ledger(w.db, TENANT).chained(draft(0)))  # fmt: skip


@pytest.mark.parametrize("held_up", ["make_branch", "add_file"])
def test_a_send_that_wakes_up_after_its_row_ended_writes_nothing_more(
    test_db: ScratchDb, tmp_path: Path, held_up: str
) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        client = w.github.client()
        real: Any = getattr(client, held_up)

        async def slow(*given: Any) -> Any:
            step = await real(*given)
            await _end(w, "failed")
            return step

        setattr(client, held_up, slow)
        w.publishing = w.make(host=client)
        done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        assert (done.code, done.pull_url) == ("publish.closed_by_a_person", None)  # what the row says
        assert w.github.pulls == []
        assert len(w.github.wrote()) == {"make_branch": 1, "add_file": 2}[held_up]

    scenario(test_db, tmp_path, use)


@pytest.mark.parametrize(
    ("ended", "number", "code"),
    [
        ("failed", None, "publish.opened_late"),
        ("opened", 7, "publish.found"),
        ("opened", 3, "publish.opened_late"),
    ],
)
def test_a_pull_request_opened_after_the_row_ended_is_audited_and_told(
    test_db: ScratchDb, tmp_path: Path, ended: Literal["opened", "failed"], number: int | None, code: str
) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        client = w.github.client()
        real: Any = client.open_pull

        async def slow(*given: Any) -> Any:
            step = await real(*given)
            await _end(w, ended, number)
            return step

        client.open_pull = slow  # type: ignore[method-assign,assignment]
        w.publishing = w.make(host=client)
        done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        assert (done.code, done.pull_url) == (code, f"https://github.com/{REPO}/pull/7")
        late = [
            r for r in await AuditRows(w.db.scoped(TENANT)).all_rows() if r.action == "publish.opened_late"
        ]
        assert [r.details["pull_number"] for r in late] == ([7] if code == "publish.opened_late" else [])
        assert [s for s, _ in await w.states()] == [ended]

    scenario(test_db, tmp_path, use)


def test_a_row_already_ended_before_the_first_write_sends_nothing(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        digest = (await w.shown(review)).plan.digest
        answered = iter([True] * 2 + [False] * 9)  # on until the row is written, then off

        async def flips() -> bool:
            return next(answered)

        w.publishing = w.make(switched_on=flips)
        done = await w.publishing.publish(SHOP, review, digest, SIGNED, principal=ADMIN)
        assert done.code == "publish.stopped"
        assert w.github.wrote() == []

    scenario(test_db, tmp_path, use)


@pytest.mark.parametrize("repo", [REPO, "corner-shop/gone", "both"])
def test_rows_that_never_become_clear_do_not_keep_a_newer_one_waiting(
    test_db: ScratchDb, tmp_path: Path, repo: str
) -> None:
    async def use(w: World) -> None:
        _, first = await _maybe(w)
        async with w.db.scoped(TENANT, SHOP).connection() as conn:
            for n in range(45):  # older ones, more than two looks take
                review, one = await w.result(), uuid4()
                where = [REPO, "corner-shop/gone"][n % 2] if repo == "both" else repo
                sql = _INSERT.replace("now()", "'2026-12-01T09:00:00Z'").replace(REPO, where)
                await conn.execute(sql, TENANT, SHOP, one, review, "main", branch_name(one), f"a/{n}.md",
                                   "a" * 64, uuid4(), "approved")  # fmt: skip
                await conn.execute(
                    "UPDATE agentzaaheen.publications SET state = 'sending', sending_at = $2"
                    " WHERE publication_id = $1", one, NOW - timedelta(days=2),
                )  # fmt: skip
            await conn.execute(
                "UPDATE agentzaaheen.publications SET state = 'maybe', code = 'publish.no_answer'"
                " WHERE state = 'sending'"
            )
        client = w.github.client()
        real, asked = client.trace, []

        async def trace(token: SecretStr, where: str, branch: str) -> Trace | None:
            assert where == REPO  # another repository's are never even asked about
            asked.append(branch)
            return await real(token, where, branch) if branch == first.branch else None

        client.trace = trace  # type: ignore[method-assign,assignment]
        w.publishing = w.make(host=client)
        w.now = NOW + timedelta(minutes=4)
        looks = 0
        while first.branch not in asked:
            looks += 1
            assert looks <= {REPO: 3, "both": 2}.get(repo, 1), "the newer one is starved"
            await w.publishing.settle(SHOP)
        row = await Publications(w.db.scoped(TENANT, SHOP)).one(first.publication_id)
        assert row is not None
        assert row.state == "failed"

    scenario(test_db, tmp_path, use)


def test_looking_now_always_says_what_came_of_it(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        async def said() -> str:
            return await w.publishing.check(SHOP)

        assert (await said()).startswith("Nothing is waiting")
        await _maybe(w)
        w.github.seen.clear()
        assert "look again in about 3 minutes" in await said()
        w.now = NOW + timedelta(minutes=2, seconds=30)
        assert "look again in about 1 minute." in await said()
        assert w.github.seen == []
        w.now = NOW + timedelta(minutes=4)
        w.on = False
        assert (await said()).startswith("Not looked for now. GitHub publishing is switched off")
        w.on = True
        w.github.full_name = "corner-shop/new-name"
        assert "did not show enough to be sure" in await said()
        await w.control.disconnect(SHOP, principal=OWNER)
        assert "no longer connected to that repository" in await said()
        w.github.full_name = REPO
        assert await w.connect() is PublisherCode.DONE
        assert (await said()).startswith("Looked on GitHub")
        assert await w.states() == [("failed", "publish.not_found")]

    scenario(test_db, tmp_path, use)


# ---- the store and the database's own rules


def test_the_store_refuses_another_projects_key_slot_and_odd_asks(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        rows = Publishers(w.db.scoped(TENANT, SHOP))
        for sealed in (_sealed(CAFE), _sealed(connector="github")):
            with pytest.raises(StoreError):
                await rows.disconnect(
                    sealed.slot, by=OWNER.actor, at=NOW, audit=lambda _: pytest.fail("audited")
                )
        assert not await rows.seen(
            "corner-shop/other", base="main", public=True, protection=Protection.NONE, at=NOW
        )
        for limit in (0, 51):
            with pytest.raises(ValueError, match="1 to 50"):
                await Publications(w.db.scoped(TENANT, SHOP)).recent(limit)
        assert publisher_says("passkey.none") == "That did not work. Please try again."
        assert publisher_says("publisher.done") == "Done."

    scenario(test_db, tmp_path, use)


_INSERT = """
INSERT INTO agentzaaheen.publications (tenant_id, project_id, publication_id, review_id, repo, public, base,
    branch, path, file_hash, untrusted, approved_by, approved_at, state)
VALUES ($1, $2, $3, $4, 'corner-shop/website', false, $5, $6, $7, $8, false, $9, now(), $10)
"""


def test_the_database_itself_holds_the_rules(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> None:
        async with world(test_db, tmp_path) as w:
            accepted, waiting = await w.result(), await w.result(decision=None)
            aside = await w.result(decision=ResultDecision.SET_ASIDE)
        conn = await connect_as(test_db.app_url, TENANT, SHOP)

        async def add(review: UUID = accepted, changes: dict[str, str] | None = None) -> UUID:
            one = uuid4()
            given = {"base": "main", "branch": branch_name(one), "path": PATH, "hash": "a" * 64,
                     "state": "approved", **(changes or {})}  # fmt: skip
            await conn.execute(
                _INSERT, TENANT, SHOP, one, review, given["base"], given["branch"], given["path"],
                given["hash"], uuid4(), given["state"],
            )  # fmt: skip
            return one

        async def move(one: UUID, change: str) -> None:
            await conn.execute(
                f"UPDATE agentzaaheen.publications SET {change} WHERE publication_id = $1",  # noqa: S608
                one,
            )

        try:
            for review in (waiting, aside):
                with pytest.raises(asyncpg.CheckViolationError, match="only an accepted result"):
                    await add(review)
            with pytest.raises(asyncpg.CheckViolationError):
                await add(uuid4())
            for wrong in (
                {"state": "sending"}, {"state": "opened"}, {"branch": "main"},
                {"branch": branch_name(uuid4())}, {"path": ".github/x.md"}, {"path": "a/../b.md"},
                {"path": "a/b.yml"}, {"path": "b.md"}, {"hash": "x"}, {"base": "a b"},
            ):  # fmt: skip
                with pytest.raises(asyncpg.CheckViolationError):
                    await add(changes=wrong)
            one = await add()
            with pytest.raises(asyncpg.UniqueViolationError):  # one live publication per result
                await add()
            for jump in (
                "state = 'opened', finished_at = now(), code = 'publish.opened', pull_number = 1",
                "state = 'maybe', code = 'publish.no_answer'",
                "state = 'approved'",
            ):
                with pytest.raises(asyncpg.CheckViolationError, match="moves only"):
                    await move(one, jump)
            await move(one, "state = 'sending', sending_at = now()")
            with pytest.raises(asyncpg.CheckViolationError, match="never changes"):
                await move(one, "state = 'maybe', code = 'publish.no_answer', sending_at = now() + '1 hour'")
            with pytest.raises(asyncpg.CheckViolationError):  # opened always has its pull request
                await move(one, "state = 'opened', finished_at = now(), code = 'publish.opened'")
            await move(one, "looked_at = now()")  # a look is written down, and nothing else with it
            with pytest.raises(asyncpg.CheckViolationError, match="moves only"):
                await move(one, "looked_at = now(), code = 'publish.x'")
            await move(one, "state = 'maybe', code = 'publish.no_answer'")
            with pytest.raises(asyncpg.UniqueViolationError):  # a maybe is still live
                await add()
            await move(one, "state = 'failed', finished_at = now(), code = 'publish.not_found'")
            with pytest.raises(asyncpg.CheckViolationError, match="moves only"):  # nor is a look written now
                await move(one, "looked_at = now()")
            for again in ("state = 'sending'", "state = 'maybe'", "state = 'opened'"):
                with pytest.raises(asyncpg.CheckViolationError, match="moves only"):
                    await move(one, again)
            await add()  # a failed one lets the result be tried again
            for fixed in ("path = 'a/b.md'", "file_hash = 'x'", "repo = 'a/b'", "review_id = review_id"):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await move(one, fixed)
            for table in ("publications", "publishers"):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute(f"DELETE FROM agentzaaheen.{table}")  # noqa: S608
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute("UPDATE agentzaaheen.publishers SET folder = '.github'")
        finally:
            await conn.close()

    run(body())


@pytest.mark.parametrize("contest", ["one result", "the last of the day"])
def test_two_transactions_at_once_never_both_begin(test_db: ScratchDb, tmp_path: Path, contest: str) -> None:
    """Both are really waiting on the workspace's lock in Postgres before either may go on."""

    async def use(w: World) -> None:
        rows = Publications(w.db.scoped(TENANT, SHOP))
        publisher = await Publishers(w.db.scoped(TENANT, SHOP)).get()
        assert publisher is not None

        async def begin(review: UUID) -> str:
            one = uuid4()
            new = NewPublication(one, review, REPO, False, "main", f"a/{one}.md", "a" * 64, False, one, NOW)
            return await rows.begin(new, publisher=publisher, audit=Ledger(w.db, TENANT).chained(draft(0)))

        if contest == "one result":
            pair, loser = [await w.result()] * 2, "already_live"
        else:
            for _ in range(4):
                assert await begin(await w.result()) == "begun"
            pair, loser = [await w.result(), await w.result()], "daily_cap"
        holder = await connect_as(test_db.app_url, TENANT, SHOP)
        try:
            async with holder.transaction():
                await holder.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('publish:' || $1::text || ':' || $2::text))",
                    str(TENANT), str(SHOP),
                )  # fmt: skip
                both = [asyncio.create_task(begin(review)) for review in pair]
                async with asyncio.timeout(10):
                    while await _waiting(holder) < 2:
                        await asyncio.sleep(0.02)
                assert not any(task.done() for task in both)
            ended = await asyncio.gather(*both)
        finally:
            await holder.close()
        assert sorted(ended) == sorted(["begun", loser])

    scenario(test_db, tmp_path, use)


async def _waiting(conn: asyncpg.Connection[asyncpg.Record]) -> int:
    """How many transactions of this database wait for an advisory lock now."""
    return int(await conn.fetchval(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    ))  # fmt: skip


def test_one_result_is_read_by_its_id_just_as_it_is_listed(test_db: ScratchDb, tmp_path: Path) -> None:
    async def use(w: World) -> None:
        review = await w.result()
        real = ChainResults(w.db, TENANT, clock=w.clock)
        assert await real.one(SHOP, review) == (await real.listed(SHOP))[0]
        assert await real.one(CAFE, review) is None
        # This one's task ended with no run, so whether it holds customer words is not known: refused.
        w.publishing = w.make(results=real)
        assert await w.why_not(review) == "publish.customer_words"

    scenario(test_db, tmp_path, use)
