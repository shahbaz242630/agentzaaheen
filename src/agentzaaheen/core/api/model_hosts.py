"""The tenant's model hosts on the Customize page: list, test, add, mark private, move a job, remove.

ADR-046 slices 1 and 4. ``GET /api/model-hosts`` lists the hosts that are not
removed: each one's label, kind, host name (never the full address, a path, a
key or which vault slot holds it), trust, uses, jobs, its last test and its
warnings, and whether customer data may go to it right now. ``switches`` is
false without a database: then the list is empty and nothing can be changed.
While documents are being read again for a new meaning model (ADR-046 slice 5),
``rereading`` says how many passages are done of how many, for "re-reading N of M".

The changes (each decided and audited by ``core.policy.model_host_control``):

- ``POST /api/model-hosts/test``: test values not saved yet (5 per 10 minutes);
  ``POST /api/model-hosts/{label}/test``: test a saved host again.
- ``POST /api/model-hosts`` (+ ``/options``): add a host (``cloud``), signed.
- ``POST /api/model-hosts/{label}/trust`` (+ ``/options``): the owner marks it
  private, with the attestation, signed. ``.../distrust``: back to cloud.
- ``POST /api/model-jobs/{job}`` (+ ``/options``): move a job to a host, signed
  (levels 2, 2b, 3 and 4, meaning and search; slice 6 adds levels 3 and 4).

Slice 6: the Add form may add the OpenAI door (kind ``openai_cloud``, no
address: it is always ``https://api.openai.com``) and give any host the
owner's price per million tokens (``price_in``, ``price_out``); the list shows
each host's price.
- ``POST /api/model-hosts/{label}/remove``: remove a host that does no job.

A change that needs a passkey answers ``model_hosts.needs_passkey`` (409) until
Windows Hello signs that exact change. Keys and tokens are ``SecretStr`` fields
with no limits of their own, on purpose: a refused field would be echoed back;
the policy layer checks them and answers a code only. Nothing here ever sends a
key back.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, SecretStr

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import HostDraft, HostSecrets, HostSummary, HostVerdict
from agentzaaheen.core.policy.model_test import HostTestReport
from agentzaaheen.core.store import HostKind, HostTrust, HostUse, ModelJob, StoreError

_STATUS = {
    HostVerdict.NOT_ALLOWED: 403,
    HostVerdict.PASSKEY_FAILED: 403,
    HostVerdict.UNKNOWN_HOST: 404,
    HostVerdict.RATE_LIMITED: 429,
    HostVerdict.BAD_LABEL: 422,
    HostVerdict.BAD_KIND: 422,
    HostVerdict.BAD_ADDRESS: 422,
    HostVerdict.BAD_MODEL: 422,
    HostVerdict.BAD_USES: 422,
    HostVerdict.BAD_AUTH: 422,
    HostVerdict.BAD_KEY: 422,
    HostVerdict.BAD_JOB: 422,
    HostVerdict.BAD_PRICE: 422,
}
_BY_CODE = {verdict.value: status for verdict, status in _STATUS.items()}


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelHostOut(_View):
    """One host as the page shows it."""

    label: str
    kind: HostKind
    host: str
    trust: HostTrust
    uses: tuple[HostUse, ...]
    jobs: tuple[ModelJob, ...]
    context_tokens: int | None
    embed_dims: int | None
    verdict: str | None
    tested_at: AwareDatetime | None
    warnings: tuple[str, ...]
    data_allowed: bool
    known_cloud: bool
    imported: bool
    price_in_usd: str | None = None
    price_out_usd: str | None = None


class RereadingOut(_View):
    """Documents being read again for the new meaning model: ``done`` passages of ``total``."""

    done: int
    total: int


class ModelHostsOut(_View):
    """The page's list. ``switches``: there is a database, so the list is the tenant's own."""

    switches: bool
    hosts: tuple[ModelHostOut, ...]
    rereading: RereadingOut | None = None


class Rereading(Protocol):
    """The job re-reading documents for meaning (``tools.dashboard_reembed.Reembed`` in real use)."""

    def progress(self) -> tuple[int, int] | None:
        """Passages done and in all while re-reading; ``None`` when there is nothing to re-read."""
        ...


class DraftIn(_View):
    """A host as the Add form gives it. The secrets are checked by the policy layer, never echoed."""

    label: str
    kind: str
    base_url: str = ""  # the OpenAI door has a fixed address, so the form sends none for it
    upstream_model: str = ""
    uses: tuple[str, ...]
    auth: str = "none"
    api_key: SecretStr | None = None
    access_id: SecretStr | None = None
    access_secret: SecretStr | None = None
    price_in: str = ""  # USD per million tokens, as typed; checked by the policy layer (slice 6)
    price_out: str = ""

    def draft(self) -> HostDraft:
        """The policy layer's draft."""
        return HostDraft(
            label=self.label,
            kind=self.kind,
            base_url=self.base_url,
            upstream_model=self.upstream_model,
            uses=frozenset(self.uses),
            auth=self.auth,
            secrets=HostSecrets(
                api_key=self.api_key,
                access_id=None if self.access_id is None else self.access_id.get_secret_value(),
                access_secret=self.access_secret,
            ),
            price_in=self.price_in,
            price_out=self.price_out,
        )


class SignedDraftIn(DraftIn):
    """The same values, with the passkey's answer once Windows Hello signed them."""

    credential: dict[str, Any] | None = None


class TrustIn(_View):
    """Whether the owner ticked the attestation (``model_trust.ATTESTATION``, shown word for word)."""

    attested: bool = False


class SignedTrustIn(TrustIn):
    """The attestation, with the passkey's answer once Windows Hello signed this host."""

    credential: dict[str, Any] | None = None


class JobIn(_View):
    """Which host a job moves to, by its label."""

    label: str


class SignedJobIn(JobIn):
    """The host, with the passkey's answer once Windows Hello signed this move."""

    credential: dict[str, Any] | None = None


class TestOut(_View):
    """What one test found: our own codes and counts, the host's model names; never an answer or a body."""

    passed: bool
    verdict: str | None
    stage: str
    code: str | None
    status: int | None
    models: tuple[str, ...]
    context_tokens: int | None
    embed_dims: int | None
    search_results: int | None
    warnings: tuple[str, ...]


class ModelHostsApi(Protocol):
    """What the routes need (``LaptopModelHosts`` in real use, acting as the signed-in person)."""

    async def read(self) -> list[HostSummary]:
        """Every host that is not removed, oldest first."""
        ...

    async def test(self, draft: HostDraft) -> tuple[HostVerdict, HostTestReport | None]:
        """Test values not saved yet."""
        ...

    async def retest(self, label: str) -> tuple[HostVerdict, HostTestReport | None]:
        """Test a saved host again and keep the result."""
        ...

    async def add_options(self, draft: HostDraft) -> dict[str, object]:
        """Windows Hello options to sign adding exactly these values."""
        ...

    async def add(self, draft: HostDraft, credential: dict[str, object] | None) -> HostVerdict:
        """Add the host once signed."""
        ...

    async def trust_options(self, label: str, attested: bool) -> dict[str, object]:
        """Windows Hello options to sign marking exactly this host private."""
        ...

    async def trust(self, label: str, attested: bool, credential: dict[str, object] | None) -> HostVerdict:
        """Mark the host private once signed (the owner alone)."""
        ...

    async def distrust(self, label: str) -> HostVerdict:
        """Take the host's private trust away."""
        ...

    async def assign_options(self, job: str, label: str) -> dict[str, object]:
        """Windows Hello options to sign moving ``job`` to exactly this host."""
        ...

    async def assign(self, job: str, label: str, credential: dict[str, object] | None) -> HostVerdict:
        """Move the job once signed."""
        ...

    async def remove(self, label: str) -> HostVerdict:
        """Remove a host that does no job."""
        ...


def _out(host: HostSummary) -> ModelHostOut:
    return ModelHostOut(
        label=host.label,
        kind=host.kind,
        host=host.host,
        trust=host.trust,
        uses=host.uses,
        jobs=host.jobs,
        context_tokens=host.context_tokens,
        embed_dims=host.embed_dims,
        verdict=host.verdict,
        tested_at=host.tested_at,
        warnings=host.warnings,
        data_allowed=host.data_allowed,
        known_cloud=host.known_cloud,
        imported=host.imported,
        price_in_usd=host.price_in_usd,
        price_out_usd=host.price_out_usd,
    )


def _tested(verdict: HostVerdict, report: HostTestReport | None) -> TestOut:
    if verdict is not HostVerdict.DONE or report is None:
        raise HTTPException(status_code=_STATUS.get(verdict, 409), detail=verdict.value)
    return TestOut(
        passed=report.passed,
        verdict=report.verdict,
        stage=report.stage,
        code=report.code,
        status=report.status,
        models=report.models,
        context_tokens=report.context_tokens,
        embed_dims=report.embed_dims,
        search_results=report.search_results,
        warnings=report.warnings,
    )


def model_host_routes(
    app: FastAPI,
    model_hosts: ModelHostsApi | None,
    refuse_foreign: Callable[..., Any],
    rereading: Rereading | None = None,
) -> None:
    """The routes for the tenant's model hosts and their jobs."""

    def reread_now() -> RereadingOut | None:
        found = None if rereading is None else rereading.progress()
        return None if found is None else RereadingOut(done=found[0], total=found[1])

    def ready() -> ModelHostsApi:
        if model_hosts is None:
            raise HTTPException(status_code=503, detail="model_hosts.read_only")
        return model_hosts

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="model_hosts.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=_BY_CODE.get(exc.code, 409), detail=exc.code) from None

    async def changed(call: Awaitable[HostVerdict]) -> ModelHostsOut:
        verdict = await stored(call)
        if verdict is not HostVerdict.DONE:
            raise HTTPException(status_code=_STATUS.get(verdict, 409), detail=verdict.value)
        return await read()

    @app.get("/api/model-hosts")
    async def read() -> ModelHostsOut:
        if model_hosts is None:
            return ModelHostsOut(switches=False, hosts=())
        hosts = await stored(model_hosts.read())
        return ModelHostsOut(switches=True, hosts=tuple(_out(h) for h in hosts), rereading=reread_now())

    @app.post("/api/model-hosts/test", dependencies=[Depends(refuse_foreign)])
    async def test(given: DraftIn) -> TestOut:
        return _tested(*await stored(ready().test(given.draft())))

    @app.post("/api/model-hosts/options", dependencies=[Depends(refuse_foreign)])
    async def add_options(given: DraftIn) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().add_options(given.draft())))

    @app.post("/api/model-hosts", dependencies=[Depends(refuse_foreign)])
    async def add(given: SignedDraftIn) -> ModelHostsOut:
        return await changed(ready().add(given.draft(), given.credential))

    @app.post("/api/model-hosts/{label}/test", dependencies=[Depends(refuse_foreign)])
    async def retest(label: str) -> TestOut:
        return _tested(*await stored(ready().retest(label)))

    @app.post("/api/model-hosts/{label}/trust/options", dependencies=[Depends(refuse_foreign)])
    async def trust_options(label: str, given: TrustIn) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().trust_options(label, given.attested)))

    @app.post("/api/model-hosts/{label}/trust", dependencies=[Depends(refuse_foreign)])
    async def trust(label: str, given: SignedTrustIn) -> ModelHostsOut:
        return await changed(ready().trust(label, given.attested, given.credential))

    @app.post("/api/model-hosts/{label}/distrust", dependencies=[Depends(refuse_foreign)])
    async def distrust(label: str) -> ModelHostsOut:
        return await changed(ready().distrust(label))

    @app.post("/api/model-hosts/{label}/remove", dependencies=[Depends(refuse_foreign)])
    async def remove(label: str) -> ModelHostsOut:
        return await changed(ready().remove(label))

    @app.post("/api/model-jobs/{job}/options", dependencies=[Depends(refuse_foreign)])
    async def assign_options(job: str, given: JobIn) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().assign_options(job, given.label)))

    @app.post("/api/model-jobs/{job}", dependencies=[Depends(refuse_foreign)])
    async def assign(job: str, given: SignedJobIn) -> ModelHostsOut:
        return await changed(ready().assign(job, given.label, given.credential))
