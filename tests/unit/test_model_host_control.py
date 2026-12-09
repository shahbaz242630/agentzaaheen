"""Customize → Models' rules with the store faked (ADR-046 slice 4): every guard, every refusal code.

The real database is behind the same flows in ``tests/integration/test_model_host_control.py``; here
the rows, the audit chain, the vault and the probe are stand-ins, so each branch is reached on purpose:
a test that must pass first, the passkey bound to exactly what is changed, owner-only trust with the
attestation and a fresh test, the known-cloud list, a job moved only to a fit host, a host doing a job
never removed, its own slots deleted (and a vault that fails to delete them only logged).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    AuditDraft,
    HostDraft,
    HostSecrets,
    HostVerdict,
    ModelHost,
    ModelHostControl,
    Principal,
)
from agentzaaheen.core.policy import model_host_control as control_module
from agentzaaheen.core.policy.model_host_control import open_host_key, slot_ref
from agentzaaheen.core.policy.model_routes import PASSED
from agentzaaheen.core.policy.model_test import HostTestLimit, HostTestReport
from agentzaaheen.core.policy.model_trust import trust_purpose
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import ModelHostRow, ModelJob, RemoveOutcome, Scoped, StoreError, StoreErrorCode
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.unit.test_dashboard_model_hosts import run
from tests.unit.test_log_door_lines import lines

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
TENANT = uuid4()
FAKE_KEY = "fake-key-" + "b8" * 10  # built here, never a real key
FAKE_ID = "3" * 32 + ".access"
FAKE_SECRET = "8" * 64
DRAFT = HostDraft(
    label="office-gpu",
    kind="openai_compatible",
    base_url="https://gpu.example.com",
    upstream_model="qwen3:8b",
    uses=frozenset({"chat", "embed"}),
    auth="bearer_access",
    secrets=HostSecrets(SecretStr(FAKE_KEY), FAKE_ID, SecretStr(FAKE_SECRET)),
)
LAN = HostDraft(
    "lan-ollama", "openai_compatible", "http://ollama:11434", "qwen3:8b", frozenset({"chat"}), "none"
)


class FakeDb:
    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> Scoped:
        return Scoped(self, tenant_id, workspace_id)  # type: ignore[arg-type]  # never connects


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Hello:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return self.clock.now if answer.get("signs") == purpose else None


class Ledger:
    """The audit chain: every draft kept (the store's own writes call ``chained``'s step)."""

    def __init__(self) -> None:
        self.drafts: list[AuditDraft] = []

    async def record(self, draft: AuditDraft) -> None:
        self.drafts.append(draft)

    def chained(self, draft: AuditDraft) -> Any:
        def build(head: object) -> None:
            self.drafts.append(draft)

        return build


@dataclass
class Rows:
    rows: list[ModelHostRow] = field(default_factory=list)
    jobs: dict[ModelJob, UUID] = field(default_factory=dict)
    replace_fails: bool = False
    assign_fails: bool = False

    async def hosts(self) -> list[ModelHostRow]:
        return list(self.rows)

    async def assignments(self) -> dict[ModelJob, UUID]:
        return dict(self.jobs)

    async def add(self, row: ModelHostRow, audit: Any) -> bool:
        if any(r.label == row.label and r.removed_at is None for r in self.rows):
            return False
        self.rows.append(row)
        audit(None)
        return True

    async def replace(self, old: UUID, new: ModelHostRow, audit: Any) -> bool:
        if self.replace_fails:
            return False
        self.rows = [replace(r, removed_at=new.changed_at) if r.host_id == old else r for r in self.rows]
        self.rows.append(new)
        self.jobs = {job: new.host_id if host == old else host for job, host in self.jobs.items()}
        audit(None)
        return True

    async def remove(self, host_id: UUID, *, at: datetime, audit: Any) -> RemoveOutcome:
        if host_id in self.jobs.values():
            return "assigned"
        self.rows = [replace(r, removed_at=at) if r.host_id == host_id else r for r in self.rows]
        audit(None)
        return "removed"

    async def assign(self, job: ModelJob, host_id: UUID, *, by: str, at: datetime, audit: Any) -> bool:
        if self.assign_fails:
            return False
        self.jobs[job] = host_id
        audit(None)
        return True


class Slot:
    def __init__(self, vault: Vault, key: tuple[UUID, str]) -> None:
        self._vault = vault
        self._key = key

    @property
    def ready(self) -> bool:
        return self._vault.ready

    async def save(self, secret: SecretStr) -> None:
        self._vault.sealed[self._key] = secret.get_secret_value()

    async def forget(self) -> bool:
        if self._vault.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return self._vault.sealed.pop(self._key, None) is not None

    async def open(self) -> SecretStr:
        return SecretStr(self._vault.sealed[self._key])


@dataclass
class Vault:
    ready: bool = True
    broken: bool = False
    sealed: dict[tuple[UUID, str], str] = field(default_factory=dict)

    def __call__(self, host_id: UUID, name: str) -> Slot:
        return Slot(self, (host_id, name))


@dataclass(frozen=True)
class Listing:
    names: tuple[str, ...] = ("qwen3:8b",)

    def context_for(self, model: str) -> int | None:
        return None


class Probe:
    def __init__(self, fail: bool) -> None:
        self._fail = fail

    async def models(self) -> Listing:
        return Listing()

    async def props_context(self) -> int | None:
        return 32768

    async def ollama_context(self, model: str) -> int | None:
        return None

    async def complete(self, model: str) -> str | None:
        if self._fail:
            raise SourceError(SourceErrorCode.AUTH, "no", detail_code="net.auth")
        return "qwen3"

    async def embed_size(self, model: str) -> int:
        return 768

    async def search(self) -> int:
        return 1

    async def aclose(self) -> None:
        return None


@dataclass
class Opener:
    fail: bool = False
    opened: list[tuple[str, HostSecrets | None]] = field(default_factory=list)

    async def __call__(self, host: ModelHost, secrets: HostSecrets | None) -> Probe:
        self.opened.append((host.label, secrets))
        return Probe(self.fail)


@dataclass
class Rig:
    control: ModelHostControl
    rows: Rows
    ledger: Ledger
    vault: Vault
    opener: Opener
    clock: Clock

    def live(self, label: str) -> ModelHostRow:
        return next(r for r in self.rows.rows if r.label == label and r.removed_at is None)

    def refusals(self) -> list[tuple[str, str]]:
        return [(d.action, d.reason_code) for d in self.ledger.drafts if d.outcome.value == "deny"]


def make(*, vault: Vault | None = None, slots: bool = True, limit: HostTestLimit | None = None) -> Rig:
    clock, rows, ledger, opener = Clock(), Rows(), Ledger(), Opener()
    store = vault or Vault()
    control = ModelHostControl(
        FakeDb(),  # type: ignore[arg-type]  # a stand-in: the rows and the ledger are swapped below
        TENANT,
        passkeys=Hello(clock),
        slots=store if slots else None,
        opener=opener,
        limit=limit or HostTestLimit(),
        clock=clock,
    )
    control._rows = rows  # type: ignore[assignment]  # the store, faked
    control._ledger = ledger  # type: ignore[assignment]  # the chain, faked
    return Rig(control, rows, ledger, store, opener, clock)


def signs(options: dict[str, object]) -> dict[str, object]:
    return {"signs": options["challenge"]}


async def added(r: Rig, draft: HostDraft = LAN) -> HostVerdict:  # a helper, not a test
    verdict, _ = await r.control.test(draft, principal=ADMIN)
    assert verdict is HostVerdict.DONE
    return await r.control.add(draft, signs(await r.control.add_options(draft)), principal=ADMIN)


async def trusted(r: Rig, label: str = "lan-ollama") -> HostVerdict:  # a helper
    options = await r.control.trust_options(label, attested=True)
    return await r.control.trust(label, attested=True, credential=signs(options), principal=OWNER)


# ---------------------------------------------------------------- the Test and adding


def test_a_passed_test_then_a_signature_adds_the_host_as_cloud_with_both_secrets_sealed() -> None:
    r = make()

    async def body() -> None:
        assert await r.control.add(DRAFT, None, principal=ADMIN) is HostVerdict.NEEDS_TEST
        await r.control.test(DRAFT, principal=ADMIN)
        assert await r.control.add(DRAFT, None, principal=ADMIN) is HostVerdict.NEEDS_PASSKEY
        assert await r.control.add(DRAFT, {"signs": "nope"}, principal=ADMIN) is HostVerdict.PASSKEY_FAILED
        options = await r.control.add_options(DRAFT)
        assert await r.control.add(DRAFT, signs(options), principal=ADMIN) is HostVerdict.DONE

    run(body())
    row = r.live("office-gpu")
    assert (row.trust, row.auth, row.verdict, row.step_up_at) == ("cloud", "bearer_access", PASSED, NOW)
    assert (row.key_ref, row.access_ref) == (
        slot_ref(row.host_id, "api_key"),
        slot_ref(row.host_id, "access_token"),
    )
    assert r.vault.sealed[(row.host_id, "api_key")] == FAKE_KEY
    assert r.vault.sealed[(row.host_id, "access_token")] == f"{FAKE_ID}\n{FAKE_SECRET}"
    assert ("model_host.add", "model_hosts.passkey_failed") in r.refusals()
    assert FAKE_KEY not in str([d.model_dump() for d in r.ledger.drafts])


def test_a_refused_test_an_old_one_or_other_values_add_nothing() -> None:
    r = make()

    async def body() -> list[HostVerdict]:
        r.opener.fail = True
        verdict, report = await r.control.test(LAN, principal=ADMIN)
        assert (verdict, report is not None and report.passed) == (HostVerdict.DONE, False)
        refused = await r.control.add(LAN, {"signs": "x"}, principal=ADMIN)
        r.opener.fail = False
        await r.control.test(LAN, principal=ADMIN)
        other = await r.control.add(replace(LAN, upstream_model="qwen3:14b"), {"signs": "x"}, principal=ADMIN)
        r.clock.now += timedelta(minutes=11)
        late = await r.control.add(LAN, {"signs": "x"}, principal=ADMIN)
        await r.control.test(replace(LAN, label="other"), principal=ADMIN)  # a new pass clears old ones
        return [refused, other, late]

    assert run(body()) == [HostVerdict.NEEDS_TEST] * 3
    assert len(r.control._passed) == 1  # only the newest pass is kept


def test_the_test_is_limited_and_refuses_bad_values_and_the_wrong_people() -> None:
    r = make(limit=HostTestLimit(most=1))

    async def body() -> list[HostVerdict]:
        first, _ = await r.control.test(LAN, principal=ADMIN)
        limited, report = await r.control.test(LAN, principal=ADMIN)
        assert report is not None
        assert report.verdict is None
        member, _ = await r.control.test(LAN, principal=MEMBER)
        bad, _ = await r.control.test(replace(LAN, label="Bad Label"), principal=ADMIN)
        return [first, limited, member, bad]

    assert run(body()) == [
        HostVerdict.DONE,
        HostVerdict.RATE_LIMITED,
        HostVerdict.NOT_ALLOWED,
        HostVerdict.BAD_LABEL,
    ]
    assert len(r.opener.opened) == 1


def test_without_a_vault_only_a_host_without_a_key_is_added() -> None:
    for rig in (make(vault=Vault(ready=False)), make(slots=False)):

        async def body(r: Rig = rig) -> list[HostVerdict]:
            await r.control.test(DRAFT, principal=ADMIN)
            with pytest.raises(PasskeyError, match=r"model_hosts\.no_vault"):
                await r.control.add_options(DRAFT)
            return [await r.control.add(DRAFT, {"signs": "x"}, principal=ADMIN), await added(r)]

        assert run(body()) == [HostVerdict.NO_VAULT, HostVerdict.DONE]


def test_a_label_already_live_is_refused_and_its_new_secrets_deleted() -> None:
    r = make()

    async def body() -> HostVerdict:
        assert await added(r, DRAFT) is HostVerdict.DONE
        again = replace(
            DRAFT, secrets=HostSecrets(SecretStr(FAKE_KEY + "x"), FAKE_ID, SecretStr(FAKE_SECRET))
        )
        return await added(r, again)

    assert run(body()) is HostVerdict.LABEL_TAKEN
    assert len(r.vault.sealed) == 2  # only the first host's two secrets


def test_a_saved_host_is_tested_again_and_the_result_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    kept: list[HostTestReport] = []

    async def record(db: object, tenant: UUID, host: ModelHost, report: HostTestReport) -> bool:
        kept.append(report)
        return True

    monkeypatch.setattr(control_module, "record_test", record)
    r = make(limit=HostTestLimit(most=2))

    async def body() -> list[HostVerdict]:
        await added(r)
        again, _ = await r.control.retest("lan-ollama", principal=ADMIN)
        limited, _ = await r.control.retest("lan-ollama", principal=ADMIN)
        unknown, _ = await r.control.retest("nobody", principal=ADMIN)
        return [again, limited, unknown]

    assert run(body()) == [HostVerdict.DONE, HostVerdict.RATE_LIMITED, HostVerdict.UNKNOWN_HOST]
    assert [k.verdict for k in kept] == [PASSED]
    assert r.opener.opened[-1] == ("lan-ollama", None)  # its own slots, never pasted values


# ---------------------------------------------------------------- private trust


def test_only_the_owner_trusts_a_host_with_the_attestation_a_fresh_test_and_a_signature() -> None:
    r = make()

    async def body() -> list[HostVerdict]:
        await added(r)
        old = r.live("lan-ollama")
        verdicts = [
            await r.control.trust("lan-ollama", attested=True, credential=None, principal=ADMIN),
            await r.control.trust("lan-ollama", attested=False, credential=None, principal=OWNER),
            await r.control.trust("nobody", attested=True, credential=None, principal=OWNER),
            await r.control.trust("lan-ollama", attested=True, credential=None, principal=OWNER),
            await r.control.trust("lan-ollama", attested=True, credential={"signs": "x"}, principal=OWNER),
        ]
        options = await r.control.trust_options("lan-ollama", attested=True)
        assert options["challenge"] == trust_purpose(old.host_id, old.base_url, old.upstream_model)
        verdicts.append(await r.control.trust("lan-ollama", attested=True, credential=signs(options),
                                              principal=OWNER))  # fmt: skip
        verdicts.append(await r.control.trust("lan-ollama", attested=True, credential=None, principal=OWNER))
        return verdicts

    assert run(body()) == [
        HostVerdict.NOT_ALLOWED,
        HostVerdict.NEEDS_ATTESTATION,
        HostVerdict.UNKNOWN_HOST,
        HostVerdict.NEEDS_PASSKEY,
        HostVerdict.PASSKEY_FAILED,
        HostVerdict.DONE,
        HostVerdict.ALREADY_PRIVATE,
    ]
    new = r.live("lan-ollama")
    assert (new.trust, new.changed_by, new.step_up_at) == ("private", OWNER.actor, NOW)
    assert len(r.rows.rows) == 2  # the old row is kept, removed


def test_a_stale_test_or_a_known_cloud_is_never_trusted() -> None:
    r = make()

    async def body() -> list[HostVerdict]:
        await added(r)
        cloud_host = replace(
            LAN, label="cloudy", base_url="https://api.openai.com", price_in="1", price_out="2"
        )
        await added(r, cloud_host)
        cloud = await r.control.trust("cloudy", attested=True, credential=None, principal=OWNER)
        r.clock.now += timedelta(hours=2)
        with pytest.raises(PasskeyError, match=r"model_hosts\.needs_test"):
            await r.control.trust_options("lan-ollama", attested=True)
        stale = await r.control.trust("lan-ollama", attested=True, credential=None, principal=OWNER)
        return [cloud, stale]

    assert run(body()) == [HostVerdict.KNOWN_CLOUD, HostVerdict.NEEDS_TEST]


def test_a_replace_that_finds_the_host_gone_says_so() -> None:
    r = make()

    async def body() -> HostVerdict:
        await added(r)
        r.rows.replace_fails = True
        return await trusted(r)

    assert run(body()) is HostVerdict.UNKNOWN_HOST


def test_taking_trust_away_writes_a_new_cloud_row() -> None:
    r = make()

    async def body() -> list[HostVerdict]:
        await added(r)
        await trusted(r)
        return [
            await r.control.distrust("lan-ollama", principal=MEMBER),
            await r.control.distrust("lan-ollama", principal=ADMIN),
            await r.control.distrust("lan-ollama", principal=ADMIN),
            await r.control.distrust("nobody", principal=ADMIN),
        ]

    assert run(body()) == [
        HostVerdict.NOT_ALLOWED,
        HostVerdict.DONE,
        HostVerdict.NOT_PRIVATE,
        HostVerdict.UNKNOWN_HOST,
    ]
    assert (r.live("lan-ollama").trust, r.live("lan-ollama").step_up_at) == ("cloud", None)


# ---------------------------------------------------------------- jobs


def test_a_job_moves_only_to_a_fit_host_with_a_signature() -> None:
    r = make()

    async def body() -> list[HostVerdict]:
        await added(r)
        tested_badly = replace(
            r.live("lan-ollama"), host_id=uuid4(), label="broken", verdict="model_host.refused_auth"
        )
        r.rows.rows.append(tested_badly)
        move = r.control.assign
        verdicts = [
            await move("level2", "lan-ollama", None, principal=MEMBER),
            await move("level9", "lan-ollama", None, principal=ADMIN),
            await move("level2", "nobody", None, principal=ADMIN),
            await move("embed", "lan-ollama", None, principal=ADMIN),
            await move("level2", "broken", None, principal=ADMIN),
            await move("level2", "lan-ollama", None, principal=ADMIN),
            await move("level2", "lan-ollama", {"signs": "x"}, principal=ADMIN),
        ]
        signed = signs(await r.control.assign_options("level2", "lan-ollama"))
        verdicts.append(await move("level2", "lan-ollama", signed, principal=ADMIN))
        verdicts.append(await move("level2", "lan-ollama", signed, principal=ADMIN))
        with pytest.raises(PasskeyError, match=r"model_hosts\.already_assigned"):
            await r.control.assign_options("level2", "lan-ollama")
        r.rows.assign_fails = True
        signed = signs(await r.control.assign_options("level2b", "lan-ollama"))
        verdicts.append(await move("level2b", "lan-ollama", signed, principal=ADMIN))
        return verdicts

    assert run(body()) == [
        HostVerdict.NOT_ALLOWED,
        HostVerdict.BAD_JOB,
        HostVerdict.UNKNOWN_HOST,
        HostVerdict.WRONG_USE,
        HostVerdict.NEEDS_TEST,
        HostVerdict.NEEDS_PASSKEY,
        HostVerdict.PASSKEY_FAILED,
        HostVerdict.DONE,
        HostVerdict.ALREADY_ASSIGNED,
        HostVerdict.ALREADY_ASSIGNED,  # moved meanwhile: the store wrote nothing
    ]
    assert r.rows.jobs == {"level2": r.live("lan-ollama").host_id}


# ---------------------------------------------------------------- removing


def test_removing_refuses_a_host_doing_a_job_and_deletes_only_its_own_slots(
    capsys: pytest.CaptureFixture[str],
) -> None:
    r = make()

    async def body() -> list[HostVerdict]:
        await added(r, DRAFT)
        await added(r)
        lan = r.live("lan-ollama")
        shared = replace(lan, host_id=uuid4(), label="shared", key_ref="server_model/api_key", auth="bearer")
        r.rows.rows.append(shared)
        r.rows.jobs["level2"] = shared.host_id
        verdicts = [
            await r.control.remove("office-gpu", principal=MEMBER),
            await r.control.remove("shared", principal=ADMIN),
            await r.control.remove("office-gpu", principal=ADMIN),
            await r.control.remove("office-gpu", principal=ADMIN),
        ]
        del r.rows.jobs["level2"]
        verdicts.append(await r.control.remove("shared", principal=ADMIN))  # an imported host's shared slot
        return verdicts

    assert run(body()) == [
        HostVerdict.NOT_ALLOWED,
        HostVerdict.STILL_ASSIGNED,
        HostVerdict.DONE,
        HostVerdict.UNKNOWN_HOST,
        HostVerdict.DONE,
    ]
    assert r.vault.sealed == {}  # office-gpu's two slots deleted; the shared one was never ours to delete
    assert ("model_host.remove", "model_hosts.still_assigned") in r.refusals()


def test_a_vault_that_cannot_delete_a_slot_is_logged_and_the_host_still_removed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    r = make()

    async def body() -> HostVerdict:
        await added(r, DRAFT)
        r.vault.broken = True
        return await r.control.remove("office-gpu", principal=ADMIN)

    assert run(body()) is HostVerdict.DONE
    assert lines(capsys, "model_host_slot_not_deleted")[0]["code"] == "store.unavailable"


def test_a_slot_another_live_host_still_names_is_kept() -> None:
    r = make()

    async def body() -> None:
        await added(r, DRAFT)
        first = r.live("office-gpu")
        twin = replace(first, host_id=uuid4(), label="twin")
        r.rows.rows.append(twin)
        assert await r.control.remove("office-gpu", principal=ADMIN) is HostVerdict.DONE

    run(body())
    assert len(r.vault.sealed) == 2


def test_the_page_lists_only_live_hosts() -> None:
    r = make()

    async def body() -> Sequence[str]:
        await added(r)
        await trusted(r)
        return [h.label for h in await r.control.hosts()]

    assert run(body()) == ["lan-ollama"]


def test_a_sealed_host_key_that_is_not_a_key_fails_closed() -> None:
    vault = Vault()
    host_id = uuid4()
    vault.sealed[(host_id, "api_key")] = "short"
    with pytest.raises(SourceError):
        run(open_host_key(vault(host_id, "api_key")))
    vault.sealed[(host_id, "api_key")] = FAKE_KEY
    assert run(open_host_key(vault(host_id, "api_key"))).get_secret_value() == FAKE_KEY


def test_a_label_that_is_not_usable_is_never_logged_or_audited() -> None:
    r = make()
    run(r.control.remove("Not\nA Label", principal=ADMIN))
    assert r.ledger.drafts[-1].details["label"] == "(not a usable label)"
