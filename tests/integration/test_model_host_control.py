"""Customize → Models through the policy layer, on a real database (ADR-046 slice 4).

- Values must pass a Test (exactly those values, key included, within 10 minutes) before they are added;
  adding needs an admin's or the owner's own passkey for exactly those values; a host starts ``cloud``.
- A key is sealed under the host's own vault slot (``model-<host id>``); the row names the slot, the
  audit never holds the key, and removing the host deletes it (never an imported host's shared slot).
- Only the owner marks a host private: a fresh passed test, not a known cloud, the attestation ticked,
  and a passkey for that host's id, address hash and model. It is a new row with a new id; the old one is
  removed and its jobs move over. Taking the trust away is the same, back to cloud.
- A job moves only to a live host used for it whose last test passed, with a passkey.
- A host that still does a job is never removed. Every change and every refusal is audited, as the
  person acting, and the chain verifies.

The probe is faked (no network); everything else is real.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.broker import SealedSlot
from agentzaaheen.core.policy import (
    HostDraft,
    HostSecrets,
    HostVerdict,
    Ledger,
    ModelHost,
    ModelHostControl,
    Principal,
    import_model_host,
)
from agentzaaheen.core.policy.model_host_control import slot_connector, slot_ref
from agentzaaheen.core.policy.model_routes import PASSED, host_from_row
from agentzaaheen.core.policy.model_test import HostTestLimit
from agentzaaheen.core.policy.model_trust import tie_of, tied, trust_purpose
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import AllSealedSecrets, AuditRows, Database, ModelHostRow, ModelHostRows
from agentzaaheen.core.vault import CredentialSlot, Keyring
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_claude_key import HOME, RING, TENANT

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
FAKE_KEY = "fake-key-" + "f6" * 10  # built here, never a real key
OTHER_KEY = "fake-key-" + "a7" * 10
DRAFT = HostDraft(
    label="office-gpu",
    kind="openai_compatible",
    base_url="https://gpu.example.com",
    upstream_model="qwen3:8b",
    uses=frozenset({"chat", "embed"}),
    auth="bearer",
    secrets=HostSecrets(api_key=SecretStr(FAKE_KEY)),
)
LAN = HostDraft(
    label="lan-ollama",
    kind="openai_compatible",
    base_url="http://ollama:11434",
    upstream_model="qwen3:8b",
    uses=frozenset({"chat"}),
    auth="none",
)
# A known cloud used for chat needs the owner's price to be added (ADR-046 slice 6).
CLOUDY = replace(LAN, label="cloudy", base_url="https://api.openai.com", price_in="1", price_out="2")
OUR_SERVER = "https://llm.agentzaaheen.com"


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, HOME))


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Hello:
    """A stand-in for Windows Hello: an answer signs exactly the purpose it names, at the clock's time."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.asked: list[str] = []

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.asked.append(purpose)
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return self.clock.now if answer.get("signs") == purpose else None


@dataclass(frozen=True)
class Listing:
    names: tuple[str, ...] = ("qwen3:8b",)

    def context_for(self, model: str) -> int | None:
        return None


@dataclass
class Answers:
    context: int | None = 32768
    failure: SourceError | None = None


class FakeProbe:
    """Answers the Test's fixed requests like a healthy llama.cpp server (or fails the completion)."""

    def __init__(self, answers: Answers) -> None:
        self._answers = answers

    async def models(self) -> Listing:
        return Listing()

    async def props_context(self) -> int | None:
        return self._answers.context

    async def ollama_context(self, model: str) -> int | None:
        return None

    async def complete(self, model: str) -> str | None:
        if self._answers.failure is not None:
            raise self._answers.failure
        return "qwen3-8b-q4"

    async def embed_size(self, model: str) -> int:
        return 768

    async def search(self) -> int:
        return 3

    async def aclose(self) -> None:
        return None


@dataclass
class Opener:
    answers: Answers = field(default_factory=Answers)
    opened: list[tuple[str, HostSecrets | None]] = field(default_factory=list)

    async def __call__(self, host: ModelHost, secrets: HostSecrets | None) -> FakeProbe:
        self.opened.append((host.label, secrets))
        return FakeProbe(self.answers)


@dataclass
class Rig:
    db: Database
    control: ModelHostControl
    hello: Hello
    opener: Opener
    clock: Clock

    async def rows(self) -> list[ModelHostRow]:
        return await ModelHostRows(self.db.scoped(TENANT)).hosts()

    async def live(self, label: str) -> ModelHostRow:
        return next(r for r in await self.rows() if r.label == label and r.removed_at is None)

    async def slots(self) -> list[tuple[str, str]]:
        dates = await AllSealedSecrets(self.db.scoped(TENANT)).dates()
        return sorted((d.slot.connector, d.slot.name) for d in dates)


def _slot(db: Database, keyring: Keyring | None, host_id: UUID, name: str) -> SealedSlot:
    where = CredentialSlot(
        tenant_id=TENANT,
        project_id=HOME,
        connector=slot_connector(host_id),
        name=name,
        environment="production",
    )
    return SealedSlot(db.scoped(TENANT, HOME), keyring, where, access="read_write")


def rig[T](
    test_db: ScratchDb,
    use: Callable[[Rig], Awaitable[T]],
    *,
    keyring: Keyring | None = RING,
    limit: HostTestLimit | None = None,
) -> T:
    async def body() -> T:
        async with open_db(test_db.app_url) as db:
            clock = Clock()
            hello, opener = Hello(clock), Opener()
            control = ModelHostControl(
                db,
                TENANT,
                passkeys=hello,
                slots=lambda host_id, name: _slot(db, keyring, host_id, name),
                opener=opener,
                limit=limit or HostTestLimit(),
                clock=clock,
            )
            found = await use(Rig(db, control, hello, opener, clock))
            assert (await Ledger(db, TENANT).verify()).ok
            return found

    return run(body())


def signs(options: dict[str, object]) -> dict[str, object]:
    """Hello's answer for exactly what these options asked to sign."""
    return {"signs": options["challenge"]}


async def imported(r: Rig) -> None:
    """Our own server's host, as the one-time import writes it: private, untested, doing every job."""
    await import_model_host(r.db, TENANT, OUR_SERVER, private=True, search=True, now=NOW)


async def added_after_a_test(r: Rig, draft: HostDraft) -> HostVerdict:
    verdict, report = await r.control.test(draft, principal=ADMIN)
    assert verdict is HostVerdict.DONE
    assert report is not None
    assert report.passed
    r.clock.now += timedelta(seconds=1)
    return await r.control.add(draft, signs(await r.control.add_options(draft)), principal=ADMIN)


async def audit(r: Rig) -> list[tuple[str, str, str, str]]:
    rows = await AuditRows(r.db.scoped(TENANT)).all_rows()
    return [(a.actor, a.action, a.outcome, a.reason_code) for a in rows if a.action.startswith("model_")]


# ---------------------------------------------------------------- adding


def test_values_must_pass_a_test_then_a_passkey_adds_them_as_cloud_with_the_key_sealed(
    test_db: ScratchDb,
) -> None:
    async def use(r: Rig) -> None:
        assert await r.control.add(DRAFT, None, principal=ADMIN) is HostVerdict.NEEDS_TEST
        with pytest.raises(PasskeyError, match=r"model_hosts\.needs_test"):
            await r.control.add_options(DRAFT)
        verdict, report = await r.control.test(DRAFT, principal=ADMIN)
        assert (verdict, report is not None and report.passed) == (HostVerdict.DONE, True)
        assert r.opener.opened[-1] == ("office-gpu", HostSecrets(api_key=SecretStr(FAKE_KEY)))
        assert await r.rows() == []  # a test saves nothing
        assert await r.control.add(DRAFT, None, principal=ADMIN) is HostVerdict.NEEDS_PASSKEY
        wrong: dict[str, object] = {"signs": "step:model-host-add:office-gpu:0000000000000000"}
        assert await r.control.add(DRAFT, wrong, principal=ADMIN) is HostVerdict.PASSKEY_FAILED
        options = await r.control.add_options(DRAFT)
        assert await r.control.add(DRAFT, signs(options), principal=ADMIN) is HostVerdict.DONE
        row = await r.live("office-gpu")
        assert (row.trust, row.auth, row.kind, row.uses) == ("cloud", "bearer", "openai_compatible",
                                                             frozenset({"chat", "embed"}))  # fmt: skip
        assert (row.verdict, row.context_tokens, row.embed_dims, row.answered_model) == (
            PASSED,
            32768,
            768,
            "qwen3-8b-q4",
        )
        assert (row.changed_by, row.step_up_at) == (ADMIN.actor, r.clock.now)
        assert row.key_ref == slot_ref(row.host_id, "api_key")
        assert row.access_ref is None
        assert await r.slots() == [(slot_connector(row.host_id), "api_key")]
        opened = await _slot(r.db, RING, row.host_id, "api_key").open()
        assert opened.get_secret_value() == FAKE_KEY
        # One passed test adds one host.
        assert await r.control.add(DRAFT, signs(options), principal=ADMIN) in {
            HostVerdict.NEEDS_TEST,
            HostVerdict.LABEL_TAKEN,
        }
        trail = await audit(r)
        assert (ADMIN.actor, "model_host.added", "allow", "model_hosts.done") in trail
        assert (ADMIN.actor, "model_host.add", "deny", "model_hosts.needs_test") in trail
        assert (ADMIN.actor, "model_host.add", "deny", "model_hosts.passkey_failed") in trail
        assert (ADMIN.actor, "model_host.tested", "info", PASSED) in trail
        everything = await AuditRows(r.db.scoped(TENANT)).all_rows()
        assert FAKE_KEY not in str([(a.target_ref, a.details) for a in everything])

    rig(test_db, use)


def test_a_test_of_other_values_or_an_old_one_does_not_let_these_be_added(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> list[HostVerdict]:
        await r.control.test(DRAFT, principal=ADMIN)
        other = replace(DRAFT, secrets=HostSecrets(api_key=SecretStr(OTHER_KEY)))
        first = await r.control.add(other, None, principal=ADMIN)  # another key: not tested
        r.clock.now += timedelta(minutes=11)
        late = await r.control.add(DRAFT, None, principal=ADMIN)  # the test is too old now
        r.opener.answers.failure = SourceError(SourceErrorCode.AUTH, "no", detail_code="net.auth")
        verdict, report = await r.control.test(DRAFT, principal=ADMIN)
        assert verdict is HostVerdict.DONE
        assert report is not None
        assert report.verdict == "model_host.refused_auth"
        refused = await r.control.add(DRAFT, None, principal=ADMIN)  # a refused test lets nothing in
        return [first, late, refused]

    assert rig(test_db, use) == [HostVerdict.NEEDS_TEST] * 3


@pytest.mark.parametrize("who", [MEMBER, VIEWER])
def test_only_an_admin_or_the_owner_tests_or_adds(test_db: ScratchDb, who: Principal) -> None:
    async def use(r: Rig) -> list[HostVerdict]:
        tested, _ = await r.control.test(DRAFT, principal=who)
        added = await r.control.add(DRAFT, {"signs": "x"}, principal=who)
        assert r.opener.opened == []
        return [tested, added]

    assert rig(test_db, use) == [HostVerdict.NOT_ALLOWED] * 2


def test_at_most_so_many_tests_per_window(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> list[HostVerdict]:
        found = [(await r.control.test(LAN, principal=ADMIN))[0] for _ in range(3)]
        assert len(r.opener.opened) == 2
        return found

    assert rig(test_db, use, limit=HostTestLimit(most=2)) == [
        HostVerdict.DONE,
        HostVerdict.DONE,
        HostVerdict.RATE_LIMITED,
    ]


def test_a_bad_draft_is_refused_before_anything_is_sent(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> list[HostVerdict]:
        bad_url, _ = await r.control.test(replace(LAN, base_url="http://u:p@ollama:11434"), principal=ADMIN)
        bad_key, _ = await r.control.test(
            replace(DRAFT, secrets=HostSecrets(api_key=SecretStr("short"))), principal=ADMIN
        )
        assert r.opener.opened == []
        return [bad_url, bad_key]

    assert rig(test_db, use) == [HostVerdict.BAD_ADDRESS, HostVerdict.BAD_KEY]


def test_a_label_already_live_is_refused_and_leaves_no_sealed_key_behind(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> tuple[HostVerdict, int]:
        assert await added_after_a_test(r, DRAFT) is HostVerdict.DONE
        r.clock.now += timedelta(seconds=1)
        again = replace(DRAFT, secrets=HostSecrets(api_key=SecretStr(OTHER_KEY)))
        verdict = await added_after_a_test(r, again)
        return verdict, len([s for s in await r.slots() if s[0].startswith("model-")])

    assert rig(test_db, use) == (HostVerdict.LABEL_TAKEN, 1)


def test_without_the_vault_a_host_with_a_key_cannot_be_added_but_one_without_can(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> list[HostVerdict]:
        await r.control.test(DRAFT, principal=ADMIN)
        with pytest.raises(PasskeyError, match=r"model_hosts\.no_vault"):
            await r.control.add_options(DRAFT)
        no_vault = await r.control.add(DRAFT, {"signs": "x"}, principal=ADMIN)
        return [no_vault, await added_after_a_test(r, LAN)]

    assert rig(test_db, use, keyring=None) == [HostVerdict.NO_VAULT, HostVerdict.DONE]


# ---------------------------------------------------------------- private trust


def test_only_the_owner_marks_a_host_private_with_the_attestation_a_fresh_test_and_a_passkey(
    test_db: ScratchDb,
) -> None:
    async def use(r: Rig) -> None:
        assert await added_after_a_test(r, LAN) is HostVerdict.DONE
        old = await r.live("lan-ollama")
        assert await r.control.trust("lan-ollama", attested=True, credential=None, principal=ADMIN) is (
            HostVerdict.NOT_ALLOWED
        )
        assert await r.control.trust("lan-ollama", attested=False, credential=None, principal=OWNER) is (
            HostVerdict.NEEDS_ATTESTATION
        )
        r.clock.now += timedelta(hours=2)  # the add's test is no longer fresh enough to trust on
        with pytest.raises(PasskeyError, match=r"model_hosts\.needs_test"):
            await r.control.trust_options("lan-ollama", attested=True)
        assert (await r.control.retest("lan-ollama", principal=ADMIN))[0] is HostVerdict.DONE
        assert (await r.live("lan-ollama")).tested_at == r.clock.now
        options = await r.control.trust_options("lan-ollama", attested=True)
        assert options["challenge"] == trust_purpose(old.host_id, old.base_url, old.upstream_model)
        assert await r.control.trust("lan-ollama", attested=True, credential=None, principal=OWNER) is (
            HostVerdict.NEEDS_PASSKEY
        )
        wrong: dict[str, object] = {
            "signs": trust_purpose(old.host_id, "http://elsewhere:11434", old.upstream_model)
        }
        assert await r.control.trust("lan-ollama", attested=True, credential=wrong, principal=OWNER) is (
            HostVerdict.PASSKEY_FAILED
        )
        signed = signs(options)
        assert await r.control.trust("lan-ollama", attested=True, credential=signed, principal=OWNER) is (
            HostVerdict.DONE
        )
        new = await r.live("lan-ollama")
        assert new.host_id != old.host_id
        assert (new.trust, new.changed_by, new.step_up_at) == ("private", OWNER.actor, r.clock.now)
        assert (new.verdict, new.tested_at, new.base_url) == (PASSED, r.clock.now, old.base_url)
        removed = next(row for row in await r.rows() if row.host_id == old.host_id)
        assert removed.removed_at == r.clock.now
        (shown,) = await r.control.hosts()
        assert (shown.trust, shown.data_allowed) == ("private", True)
        assert await r.control.trust("lan-ollama", attested=True, credential=signed, principal=OWNER) is (
            HostVerdict.ALREADY_PRIVATE
        )
        trail = await audit(r)
        assert (OWNER.actor, "model_host.trusted", "allow", "model_hosts.done") in trail
        assert (ADMIN.actor, "model_host.trust", "deny", "model_hosts.not_allowed") in trail
        assert (OWNER.actor, "model_host.trust", "deny", "model_hosts.needs_attestation") in trail

    rig(test_db, use)


def test_a_known_cloud_is_never_marked_private(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> tuple[HostVerdict, bool]:
        assert await added_after_a_test(r, CLOUDY) is HostVerdict.DONE
        verdict = await r.control.trust("cloudy", attested=True, credential={"signs": "x"}, principal=OWNER)
        (shown,) = await r.control.hosts()
        return verdict, shown.known_cloud

    assert rig(test_db, use) == (HostVerdict.KNOWN_CLOUD, True)


def test_taking_trust_away_is_a_new_cloud_row_and_pauses_folders_approved_for_the_old_one(
    test_db: ScratchDb,
) -> None:
    async def use(r: Rig) -> None:
        await added_after_a_test(r, LAN)
        options = await r.control.trust_options("lan-ollama", attested=True)
        await r.control.trust("lan-ollama", attested=True, credential=signs(options), principal=OWNER)
        private = await r.live("lan-ollama")
        approval = tie_of(host_from_row(private))
        assert tied(approval, host_from_row(private))
        assert await r.control.distrust("lan-ollama", principal=MEMBER) is HostVerdict.NOT_ALLOWED
        assert await r.control.distrust("lan-ollama", principal=ADMIN) is HostVerdict.DONE
        cloud = await r.live("lan-ollama")
        assert (cloud.trust, cloud.step_up_at, cloud.host_id != private.host_id) == ("cloud", None, True)
        assert not tied(approval, host_from_row(cloud))
        assert await r.control.distrust("lan-ollama", principal=ADMIN) is HostVerdict.NOT_PRIVATE
        assert await r.control.distrust("nobody", principal=ADMIN) is HostVerdict.UNKNOWN_HOST

    rig(test_db, use)


# ---------------------------------------------------------------- jobs and removing


def test_a_job_moves_only_to_a_host_used_for_it_whose_test_passed_with_a_passkey(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> None:
        await imported(r)
        await added_after_a_test(r, LAN)
        lan = await r.live("lan-ollama")
        move = r.control.assign
        assert await move("embed", "lan-ollama", None, principal=ADMIN) is HostVerdict.WRONG_USE
        assert await move("level9", "lan-ollama", None, principal=ADMIN) is HostVerdict.BAD_JOB
        # level 3 is assignable from slice 6, but a cloud host without a price is not counted by the caps
        assert await move("level3", "lan-ollama", None, principal=ADMIN) is HostVerdict.NEEDS_PRICE
        assert await move("level2", "nobody", None, principal=ADMIN) is HostVerdict.UNKNOWN_HOST
        assert await move("level2", "local-gemma", None, principal=ADMIN) is HostVerdict.NEEDS_TEST
        assert await move("level2", "lan-ollama", None, principal=MEMBER) is HostVerdict.NOT_ALLOWED
        assert await move("level2", "lan-ollama", None, principal=ADMIN) is HostVerdict.NEEDS_PASSKEY
        signed = signs(await r.control.assign_options("level2", "lan-ollama"))
        assert await move("level2", "lan-ollama", signed, principal=ADMIN) is HostVerdict.DONE
        assigned = await ModelHostRows(r.db.scoped(TENANT)).assignments()
        assert assigned["level2"] == lan.host_id
        assert assigned["level2b"] != lan.host_id  # only the job asked for
        assert await r.control.assign("level2", "lan-ollama", signed, principal=ADMIN) is (
            HostVerdict.ALREADY_ASSIGNED
        )
        with pytest.raises(PasskeyError, match=r"model_hosts\.already_assigned"):
            await r.control.assign_options("level2", "lan-ollama")
        assert (ADMIN.actor, "model_assignment.moved", "allow", "model_hosts.done") in await audit(r)

    rig(test_db, use)


def test_a_host_doing_a_job_is_never_removed_and_removing_deletes_only_its_own_slots(
    test_db: ScratchDb,
) -> None:
    async def use(r: Rig) -> None:
        await imported(r)
        await added_after_a_test(r, DRAFT)
        added = await r.live("office-gpu")
        assert await r.control.remove("local-gemma", principal=ADMIN) is HostVerdict.STILL_ASSIGNED
        assert await r.control.remove("office-gpu", principal=MEMBER) is HostVerdict.NOT_ALLOWED
        assert await r.control.remove("office-gpu", principal=ADMIN) is HostVerdict.DONE
        assert await r.slots() == []  # its own key is gone
        assert [row.label for row in await r.rows() if row.removed_at is None] == ["local-gemma"]
        assert next(row for row in await r.rows() if row.host_id == added.host_id).removed_at == r.clock.now
        assert await r.control.remove("office-gpu", principal=ADMIN) is HostVerdict.UNKNOWN_HOST
        trail = await audit(r)
        assert (ADMIN.actor, "model_host.removed", "allow", "model_hosts.done") in trail
        assert (ADMIN.actor, "model_host.remove", "deny", "model_hosts.still_assigned") in trail

    rig(test_db, use)


def test_the_page_lists_live_hosts_with_their_jobs_and_never_a_slot(test_db: ScratchDb) -> None:
    async def use(r: Rig) -> None:
        await imported(r)
        await added_after_a_test(r, DRAFT)
        ours, gpu = await r.control.hosts()
        assert (ours.label, ours.imported, ours.data_allowed, ours.jobs) == (
            "local-gemma",
            True,
            True,
            ("level2", "level2b", "embed", "search"),
        )
        assert (gpu.label, gpu.host, gpu.trust, gpu.jobs, gpu.data_allowed) == (
            "office-gpu",
            "gpu.example.com",
            "cloud",
            (),
            False,
        )
        assert "model-" not in repr((ours, gpu))
        assert FAKE_KEY not in repr((ours, gpu))

    rig(test_db, use)
