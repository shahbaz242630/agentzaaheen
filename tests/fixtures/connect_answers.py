"""Vendors' answers to the F21 key probes, scrubbed, sent through the core's real probe client.

Each answer copies the shape the vendor's public documentation (or open
source) gives for that request: the status, the error body's fields and the
headers a connector reads. Request ids, account ids, links and keys are
replaced with made-up values; no real key or account was used.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net import ProbeClient
from agentzaaheen.core.registry.connectors import ConnectSpec, read_connect, read_connector
from agentzaaheen.core.sdk import Connectable, ConnectSettings, ProbeAnswer, ProbeResult

REQUEST_ID = "00000000-0000-4000-8000-000000000000"

# ---- Paddle (developer.paddle.com: errors/shared/forbidden, the shared error shape)


def paddle_error(code: str, detail: str) -> dict[str, object]:
    """Paddle's error body: ``error.type``, ``error.code``, ``error.detail``, then ``meta.request_id``."""
    return {
        "error": {
            "type": "request_error",
            "code": code,
            "detail": detail,
            "documentation_url": f"https://developer.paddle.com/v1/errors/shared/{code}",
        },
        "meta": {"request_id": REQUEST_ID},
    }


PADDLE_READ_OK = ProbeAnswer(
    200,
    {
        "data": [{"id": "sub_01aaaaaaaaaaaaaaaaaaaaaaaa", "status": "active"}],
        "meta": {"request_id": REQUEST_ID, "pagination": {"per_page": 1, "has_more": False}},
    },
)
PADDLE_READ_NO_PERMISSION = ProbeAnswer(
    403, paddle_error("forbidden", "You aren't permitted to perform this request.")
)
PADDLE_READ_BAD_KEY = ProbeAnswer(
    401,
    paddle_error("authentication_malformed", "Authentication header included, but incorrectly formatted."),
)
# What a live read-only key got for POST /products {} (5 Dec 2026, status and code only): the content is
# checked before the permissions, so a key that can write gets the same. Paddle therefore has no write probe.
PADDLE_WRITE_ANY_KEY = ProbeAnswer(400, paddle_error("bad_request", "Invalid request."))

# ---- GitHub (docs.github.com: REST errors; fine-grained tokens get "Resource not accessible ...")

GITHUB_DOCS = "https://docs.github.com/rest"
GITHUB_ENDS = "2027-03-01 12:00:00 UTC"
GITHUB_READ_OK = ProbeAnswer(
    200,
    {},  # a JSON array of repositories: the probe client keeps objects only, and the status is what counts
    {"github-authentication-token-expiration": GITHUB_ENDS, "x-github-request-id": "0000:0000:0000"},
)
GITHUB_READ_BAD_KEY = ProbeAnswer(
    401, {"message": "Bad credentials", "documentation_url": GITHUB_DOCS, "status": "401"}
)
GITHUB_WRITE_REFUSED = ProbeAnswer(
    403,
    {
        "message": "Resource not accessible by personal access token",
        "documentation_url": "https://docs.github.com/rest/git/blobs#create-a-blob",
        "status": "403",
    },
)
GITHUB_WRITE_VALIDATED = ProbeAnswer(  # a token with Contents: write: GitHub checked the fields
    422,
    {
        "message": 'Invalid request.\n\n"content" wasn\'t supplied.',
        "documentation_url": "https://docs.github.com/rest/git/blobs#create-a-blob",
        "status": "422",
    },
)
GITHUB_WRITE_NO_REPO = ProbeAnswer(404, {"message": "Not Found", "documentation_url": GITHUB_DOCS})
GITHUB_WRITE_CREATED = ProbeAnswer(
    201, {"sha": "c" * 40, "url": "https://api.github.com/repos/x/y/git/blobs/c"}
)

# ---- Supabase (supabase.com/docs: Management API; a scoped token lacking a permission gets 403)

SUPABASE_READ_OK = ProbeAnswer(200, {"id": "abcdefghijklmnopqrst", "status": "ACTIVE_HEALTHY"})
SUPABASE_READ_BAD_KEY = ProbeAnswer(401, {"message": "Unauthorized"})
SUPABASE_WRITE_REFUSED = ProbeAnswer(403, {"message": "Resource context not found"})  # seen 5 Dec 2026
SUPABASE_WRITE_VALIDATED = ProbeAnswer(  # a token that may create projects: the missing fields were checked
    400, {"message": ["name must be a string", "organization_slug must be a string"]}
)
SUPABASE_WRITE_CREATED = ProbeAnswer(201, {"id": "abcdefghijklmnopqrst", "status": "COMING_UP"})

# ---- Healthchecks (github.com/healthchecks/healthchecks: hc/api/decorators.py, hc/api/views.py)

HEALTHCHECKS_READ_OK = ProbeAnswer(
    200,
    {
        "checks": [
            {
                "name": "",
                "slug": "app-backups",
                "tags": "my-product nightly",
                "status": "up",
                "last_ping": "2026-12-05T08:00:00+00:00",
                "unique_key": "a" * 40,  # a read-only key's answer has this in place of the uuid and ping url
            }
        ]
    },
)
HEALTHCHECKS_READ_BAD_KEY = ProbeAnswer(401, {"error": "wrong api key"})
HEALTHCHECKS_WRITE_REFUSED = ProbeAnswer(401, {"error": "wrong api key"})  # a read-only key on a write
HEALTHCHECKS_WRITE_VALIDATED = ProbeAnswer(  # a read-write key: the timeout failed the field check
    400, {"error": "json validation error: timeout is not a number"}
)
HEALTHCHECKS_WRITE_FULL = ProbeAnswer(403, {})  # a read-write key on a full project: proves nothing
HEALTHCHECKS_WRITE_CREATED = ProbeAnswer(201, {"slug": "", "status": "new"})


# ---- Stripe (docs.stripe.com/api/errors: ``error.type``, ``error.code``, ``error.message``, ``error.param``)


def stripe_error(
    kind: str, message: str, code: str | None = None, param: str | None = None
) -> dict[str, object]:
    """Stripe's error body: everything under ``error``; ``code`` and ``param`` only when Stripe sends them."""
    error: dict[str, object] = {
        "type": kind,
        "message": message,
        "request_log_url": "https://example.invalid/log",
    }
    if code is not None:
        error["code"] = code
    if param is not None:
        error["param"] = param
    return {"error": error}


STRIPE_READ_OK = ProbeAnswer(
    200,
    {"object": "list", "url": "/v1/subscriptions", "data": [], "has_more": False},
    {"request-id": "req_FakeFakeFake0000"},
)
STRIPE_READ_BAD_KEY = ProbeAnswer(
    401, stripe_error("invalid_request_error", "Invalid API Key provided.", code="api_key_invalid")
)
# What a read-only restricted key gets for POST /v1/products with no name (status seen 5 Dec 2026):
# the permission check comes first. The message names the key in part; it is never kept or shown.
STRIPE_WRITE_REFUSED = ProbeAnswer(
    403,
    stripe_error(
        "invalid_request_error",
        "The provided key does not have the required permissions for this endpoint.",
    ),
)
STRIPE_WRITE_VALIDATED = ProbeAnswer(  # a key that may write products: Stripe checked the missing name
    400,
    stripe_error(
        "invalid_request_error", "Missing required param: name.", code="parameter_missing", param="name"
    ),
)
STRIPE_WRITE_CREATED = ProbeAnswer(200, {"id": "prod_FakeFakeFake0000", "object": "product"})
STRIPE_WRITE_NOT_FOUND = ProbeAnswer(404, stripe_error("invalid_request_error", "Unrecognized request URL."))


CONNECTORS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins" / "connectors"


def connect_spec(connector: str) -> ConnectSpec:
    """The connector's ``connect:`` block, read from its real ``plugin.yaml``."""
    spec = read_connect(CONNECTORS / connector)
    assert spec is not None, f"{connector} has no connect block"
    return spec


def egress_host(connector: str) -> str:
    """The connector's first egress host: where the core sends its probes."""
    return read_connector(CONNECTORS / connector).hosts[0]


def _response(answer: ProbeAnswer) -> httpx.Response:
    return httpx.Response(answer.status, json=dict(answer.body), headers=dict(answer.headers))


def through_probe_client(  # the connector, its key and both answers, named
    connector: str,
    connectable: Connectable,
    key_headers: Mapping[str, SecretStr],
    settings: ConnectSettings,
    read: ProbeAnswer,
    write: ProbeAnswer,
) -> tuple[ProbeResult, ProbeResult, list[httpx.Request]]:
    """Both probes sent through the core's real ``ProbeClient``, limited to the manifest's routes.

    The routes are filled from ``settings`` as the core fills them (``ConnectSpec.probe_routes``).
    For a connector with ``write_probe: unavailable`` the client knows the read route only, so the
    connector's write probe could not send anything even if it tried.
    """
    spec = connect_spec(connector)
    seen: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _response(read if request.method == "GET" else write)

    async def body() -> tuple[ProbeResult, ProbeResult]:
        async with ProbeClient(
            egress_host(connector),
            routes=spec.probe_routes(settings),
            secret_headers=key_headers,
            transport=httpx.MockTransport(serve),
        ) as http:
            return await connectable.read_probe(http, settings), await connectable.write_probe(http, settings)

    read_result, write_result = asyncio.run(body())
    return read_result, write_result, seen
