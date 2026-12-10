"""The model host Test's probe client: a few fixed requests to a customer's model host, never customer data.

ADR-046 slice 3. A customer adds their own model host (llama.cpp, vLLM, Ollama,
LM Studio, SearXNG for search) by its address. Before anything is sent, the
address is checked (:func:`check_address`, then :func:`pin`):

- ``cloud`` hosts: https on port 443, a name (never an IP number) that is not
  a local one, and every address it points to public (``check_public``).
- ``private`` hosts: https on any port, its addresses either all public or
  all private (never mixed); plain http only when every address is private
  (``check_private``: loopback, RFC 1918, CGNAT 100.64/10 or IPv6 ULA; a
  single-label compose name such as ``ollama`` follows the same rule).
- A key or token goes over plain http only to this machine (every address
  loopback) or to a compose service name (one label, every address private).
  One more case for the model key alone (ADR-SEC-018 §6): the bundle's app,
  in Docker, reaching a model server running natively on the same machine at
  exactly ``host.docker.internal``, when every address that name resolves to
  is the container's own default-route gateway (``core.net.host_gateway``).
  The Cloudflare Access token never goes there over plain http.
- Never: a user or password in the address, a path, query or fragment, the
  ports of SSH, Postgres or Redis (22, 5432, 6379), a cloud metadata name, or
  a link-local or metadata address.

The connection goes to the checked number (**pinned**), the name kept for the
Host header and TLS, and every request looks the name up again: a host that
moves to the other side of the network (public to private or back) is
refused, so a name cannot be turned against this machine's network between
two requests (DNS rebinding).

:class:`ModelProbe` can send only these requests: ``GET /v1/models``,
``GET /props`` (llama.cpp), ``POST /api/show`` (Ollama), one tiny
``POST /v1/chat/completions`` with fixed words, one ``POST /v1/embeddings``
with one fixed word, and ``GET /search?q=test&format=json`` (SearXNG). No
redirects, every answer size-capped and time-boxed, and a failure carries a
code and the HTTP status only: **never the body**, so the Test can never be
used to read an internal service. The answer's text is never kept; only the
counts and names the Test needs.
"""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Literal, Self
from urllib.parse import urlsplit

import httpx

from agentzaaheen.core.net.client import decode_object, read_capped, refuse_status
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.host_gateway import HOST_GATEWAY_NAME, GatewaySource, is_this_machine, this_machine
from agentzaaheen.core.net.model import (
    ACCESS_ID_HEADER,
    ACCESS_SECRET_HEADER,
    MAX_MODEL_NAME_CHARS,
    AccessSource,
    KeySource,
    check_model_name,
)
from agentzaaheen.core.net.public import (
    LOCAL_SUFFIXES,
    AddressClass,
    Resolver,
    address_class,
    check_private,
    check_public,
    is_ip_literal,
    is_loopback,
    is_metadata_name,
    pinned_url,
    resolve,
)
from agentzaaheen.core.sdk import SourceError

Trust = Literal["private", "cloud"]

OPENAI_HOST = "api.openai.com"  # the OpenAI door's one host (``core.net.openai_door`` speaks to it)
REFUSED_PORTS = frozenset({22, 5432, 6379})  # SSH, Postgres, Redis: never a model host
MODELS_PATH = "/v1/models"
PROPS_PATH = "/props"
OLLAMA_SHOW_PATH = "/api/show"
CHAT_PATH = "/v1/chat/completions"
EMBED_PATH = "/v1/embeddings"
SEARCH_PATH = "/search"
READY_PROMPT = "Reply with the single word: ready"
READY_MAX_TOKENS = 5
EMBED_WORD = "ready"
SEARCH_WORDS = "test"
LIST_DEADLINE_S = 10.0  # the models list and the optional context probes
CHAT_DEADLINE_S = 60.0  # the tiny completion
EMBED_DEADLINE_S = 30.0
SEARCH_DEADLINE_S = 20.0
MAX_LIST_BYTES = 1024 * 1024
MAX_PROPS_BYTES = 256 * 1024
MAX_SHOW_BYTES = 1024 * 1024  # Ollama's show answer carries the model's template and licence
MAX_CHAT_BYTES = 64 * 1024
MAX_EMBED_BYTES = 1024 * 1024  # room to read a vector over the size limit and say so
MAX_SEARCH_BYTES = 2 * 1024 * 1024
MAX_NAMES = 100
MAX_CONTEXT = 10_000_000  # anything larger is not a real context window
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_DEFAULT_PORTS = {"http": 80, "https": 443}


@dataclass(frozen=True)
class CheckedAddress:
    """A model host's address that passed the rules that need no lookup."""

    scheme: Literal["http", "https"]
    host: str
    port: int
    trust: Trust
    carries_key: bool
    carries_access: bool = False  # Cloudflare Access's token (``carries_key`` is true with it too)

    @property
    def host_header(self) -> str:
        """The Host header: the name (IPv6 in brackets), with the port when it is not the default."""
        name = f"[{self.host}]" if ":" in self.host else self.host
        return name if self.port == _DEFAULT_PORTS[self.scheme] else f"{name}:{self.port}"

    @property
    def compose_name(self) -> bool:
        """A single-label name (``ollama``, ``llama``): a service on the compose network, not an IP number."""
        return "." not in self.host and not is_ip_literal(self.host)


def check_address(
    base_url: str, trust: Trust, *, carries_key: bool, carries_access: bool = False
) -> CheckedAddress:
    """The address's shape for this trust class, or ``NetError(BLOCKED)``; no lookup is made here.

    ``carries_key`` is true when anything secret goes with the requests (a key or the Access token);
    ``carries_access`` says the Access token is among it.
    """
    parts = urlsplit(base_url)
    try:
        port = parts.port
    except ValueError:
        raise NetError(NetErrorCode.BLOCKED, "the port is not a number") from None
    if parts.username is not None or parts.password is not None:
        raise NetError(NetErrorCode.BLOCKED, "credentials are never put in a url")
    if parts.query or parts.fragment or parts.path.strip("/"):
        raise NetError(NetErrorCode.BLOCKED, "a model host's address is just a scheme, host and port")
    scheme = parts.scheme
    if scheme not in ("http", "https"):
        raise NetError(NetErrorCode.BLOCKED, "only https, or http on a private network, is allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise NetError(NetErrorCode.BLOCKED, "the address has no host")
    if is_metadata_name(host):
        raise NetError(NetErrorCode.BLOCKED, "the name is a cloud metadata service")
    port = port if port is not None else _DEFAULT_PORTS[scheme]
    if port in REFUSED_PORTS:
        raise NetError(NetErrorCode.BLOCKED, "that port belongs to SSH, Postgres or Redis")
    if trust == "cloud":
        if scheme != "https" or port != _DEFAULT_PORTS["https"]:
            raise NetError(NetErrorCode.BLOCKED, "a cloud host is reached by https on the normal port")
        if is_ip_literal(host):
            raise NetError(NetErrorCode.BLOCKED, "a cloud host is named, never an IP number")
        if "." not in host or host.endswith(LOCAL_SUFFIXES):
            raise NetError(NetErrorCode.BLOCKED, "a cloud host's name is a public one")
    return CheckedAddress(
        scheme="https" if scheme == "https" else "http",
        host=host,
        port=port,
        trust=trust,
        carries_key=carries_key or carries_access,
        carries_access=carries_access,
    )


async def pin(
    address: CheckedAddress, resolver: Resolver, *, gateway: GatewaySource | None = None
) -> tuple[AddressClass, str]:
    """Which side of the network the host is on, and the one number to connect to; else ``NetError``.

    Made again before every request, so the caller can check the side has not changed. ``gateway``
    says which number is the machine this container runs on (read only for ``host.docker.internal``;
    by default :func:`~agentzaaheen.core.net.host_gateway.this_machine`).
    """
    numbers: list[str]
    side: AddressClass
    if address.trust == "cloud":
        numbers, side = await check_public(address.host, resolver), "public"
    elif address.scheme == "http":
        numbers, side = await check_private(address.host, resolver), "private"
    else:
        side, numbers = await address_class(address.host, resolver)
    if address.carries_key and address.scheme == "http":
        local = all(is_loopback(number) for number in numbers)
        if not (local or address.compose_name or _docker_host(address, numbers, gateway)):
            raise NetError(
                NetErrorCode.BLOCKED, "a key goes over plain http only to this machine or a compose service"
            )
    return side, sorted(numbers, key=lambda number: ":" in number)[0]  # IPv4 first


def _docker_host(address: CheckedAddress, numbers: list[str], gateway: GatewaySource | None) -> bool:
    """ADR-SEC-018 §6: the model key (never the Access token) to the container's own host machine."""
    if address.host != HOST_GATEWAY_NAME or address.carries_access:
        return False
    return is_this_machine(numbers, (gateway or this_machine)())


@dataclass(frozen=True)
class ModelList:
    """What ``GET /v1/models`` answered: the names offered and, from vLLM, each one's context length."""

    names: tuple[str, ...]
    contexts: Mapping[str, int]

    def context_for(self, model: str) -> int | None:
        """The ``max_model_len`` vLLM gave ``model`` (or the only model offered), if it said one."""
        if model in self.contexts:
            return self.contexts[model]
        if len(self.contexts) == 1 and len(self.names) == 1:
            return next(iter(self.contexts.values()))
        return None


class ModelProbe:
    """Sends a model host only the Test's fixed requests, to its pinned address. Use :meth:`open`."""

    def __init__(  # noqa: PLR0913  # the checked address, its side, the two secrets, the lookup, the wire
        self,
        address: CheckedAddress,
        side: AddressClass,
        *,
        access: AccessSource | None,
        model_key: KeySource | None,
        resolver: Resolver,
        transport: httpx.AsyncBaseTransport | None,
    ) -> None:
        self._address = address
        self._side = side
        self._access = access
        self._model_key = model_key
        self._resolver = resolver
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(CHAT_DEADLINE_S, connect=5.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    @classmethod
    async def open(  # noqa: PLR0913  # the address, its class, the two secrets, the lookup, the wire
        cls,
        base_url: str,
        *,
        trust: Trust,
        access: AccessSource | None = None,
        model_key: KeySource | None = None,
        resolver: Resolver = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> ModelProbe:
        """A probe for ``base_url``, once its address passed every rule; else ``NetError`` (nothing sent)."""
        address = check_address(
            base_url, trust, carries_key=model_key is not None, carries_access=access is not None
        )
        try:
            async with asyncio.timeout(LIST_DEADLINE_S):
                side, _ = await pin(address, resolver)
        except TimeoutError:
            raise NetError(NetErrorCode.TIMEOUT, "the name took too long to look up") from None
        return cls(address, side, access=access, model_key=model_key, resolver=resolver, transport=transport)

    @property
    def host(self) -> str:
        """The host name alone, for log lines."""
        return self._address.host

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection pool."""
        await self._http.aclose()

    # ---------------------------------------------------------------- the fixed requests

    async def models(self) -> ModelList:
        """``GET /v1/models``: the names offered (at most 100) and vLLM's ``max_model_len`` per name."""
        payload = await self._request("GET", MODELS_PATH, limit=MAX_LIST_BYTES, deadline_s=LIST_DEADLINE_S)
        data = payload.get("data")
        if not isinstance(data, list):
            raise NetError(NetErrorCode.BAD_RESPONSE, "the models list has no data", status=200)
        names: list[str] = []
        contexts: dict[str, int] = {}
        for item in data:
            name = clean_name(item.get("id")) if isinstance(item, dict) else None
            if name is None or name in names:
                continue
            names.append(name)
            context = _context(item.get("max_model_len"))
            if context is not None:
                contexts[name] = context
            if len(names) == MAX_NAMES:
                break
        return ModelList(tuple(names), contexts)

    async def props_context(self) -> int | None:
        """llama.cpp's context length from ``GET /props`` (``n_ctx``), if it says one."""
        payload = await self._request("GET", PROPS_PATH, limit=MAX_PROPS_BYTES, deadline_s=LIST_DEADLINE_S)
        settings = payload.get("default_generation_settings")
        nested = settings.get("n_ctx") if isinstance(settings, dict) else None
        return _context(payload.get("n_ctx")) or _context(nested)

    async def ollama_context(self, model: str) -> int | None:
        """Ollama's context length for ``model`` from ``POST /api/show`` (a ``….context_length`` key)."""
        body: dict[str, object] = {"model": check_model_name(model)}
        payload = await self._request(
            "POST", OLLAMA_SHOW_PATH, body=body, limit=MAX_SHOW_BYTES, deadline_s=LIST_DEADLINE_S
        )
        info = payload.get("model_info")
        if not isinstance(info, dict):
            return None
        for key, value in info.items():
            if isinstance(key, str) and key.endswith(".context_length"):
                found = _context(value)
                if found is not None:
                    return found
        return None

    async def complete(self, model: str) -> str | None:
        """One tiny completion with fixed words; the answer's ``model`` field (checked), never its text.

        OpenAI's own API (the OpenAI door, ADR-046 slice 6) is asked with its newer limit field and no
        temperature: its reasoning models refuse ``max_tokens`` and any temperature but the default.
        """
        body: dict[str, object] = {
            "model": check_model_name(model),
            "messages": [{"role": "user", "content": READY_PROMPT}],
            "stream": False,
        }
        if self._address.host == OPENAI_HOST:
            body["max_completion_tokens"] = READY_MAX_TOKENS
        else:
            body["max_tokens"] = READY_MAX_TOKENS
            body["temperature"] = 0
        payload = await self._request(
            "POST", CHAT_PATH, body=body, limit=MAX_CHAT_BYTES, deadline_s=CHAT_DEADLINE_S
        )
        choices = payload.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(first, dict) or not isinstance(first.get("message"), dict):
            raise NetError(NetErrorCode.BAD_RESPONSE, "the answer has no message", status=200)
        return clean_name(payload.get("model"))

    async def embed_size(self, model: str) -> int:
        """The length of the meaning of one fixed word (``POST /v1/embeddings``)."""
        body: dict[str, object] = {"model": check_model_name(model), "input": [EMBED_WORD]}
        payload = await self._request(
            "POST", EMBED_PATH, body=body, limit=MAX_EMBED_BYTES, deadline_s=EMBED_DEADLINE_S
        )
        data = payload.get("data")
        item = data[0] if isinstance(data, list) and len(data) == 1 else None
        numbers = item.get("embedding") if isinstance(item, dict) else None
        if not isinstance(numbers, list) or not numbers or not all(_finite(n) for n in numbers):
            raise NetError(NetErrorCode.BAD_RESPONSE, "the meaning is not one list of numbers", status=200)
        return len(numbers)

    async def search(self) -> int:
        """``GET /search?q=test&format=json``: how many results the answer's ``results`` list holds.

        Only the Access token goes with it, never the model's key (as with our own search).
        """
        params = {"q": SEARCH_WORDS, "format": "json"}
        payload = await self._request(
            "GET", SEARCH_PATH, params=params, limit=MAX_SEARCH_BYTES, deadline_s=SEARCH_DEADLINE_S, key=False
        )
        results = payload.get("results")
        if not isinstance(results, list):
            raise NetError(NetErrorCode.BAD_RESPONSE, "the search did not answer with results", status=200)
        return len(results)

    # ---------------------------------------------------------------- one request

    async def _request(  # noqa: PLR0913  # the method, the path, what goes with it, the caps, the key
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        params: dict[str, str] | None = None,
        limit: int,
        deadline_s: float,
        key: bool = True,
    ) -> dict[str, object]:
        extensions = (
            {"sni_hostname": self._address.host}
            if self._address.scheme == "https" and not is_ip_literal(self._address.host)
            else {}
        )
        try:
            async with asyncio.timeout(deadline_s):  # the lookup, the secrets and the answer, together
                side, number = await pin(self._address, self._resolver)
                if side != self._side:
                    raise NetError(NetErrorCode.BLOCKED, "the host moved to another kind of network")
                headers = {"Host": self._address.host_header, "Accept": "application/json"}
                headers |= await self._access_headers()
                if key:
                    headers |= await self._key_header()
                url = pinned_url(self._address.scheme, number, self._address.port) + path
                async with self._http.stream(
                    method, url, json=body, params=params, headers=headers, extensions=extensions
                ) as response:
                    refuse_status(response.status_code)
                    raw = await read_capped(response, limit)
        except (httpx.TimeoutException, TimeoutError):
            raise NetError(NetErrorCode.TIMEOUT, "the model host took too long") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the model host") from None
        except httpx.RequestError:  # e.g. a corrupt compressed body: a refusal, never a crash
            raise NetError(NetErrorCode.BAD_RESPONSE, "the answer could not be read") from None
        try:
            return decode_object(raw)
        except RecursionError:  # absurdly nested JSON
            raise NetError(NetErrorCode.BAD_RESPONSE, "the answer could not be read", status=200) from None

    async def _access_headers(self) -> dict[str, str]:
        if self._access is None:
            return {}
        try:
            token = await self._access()
        except SourceError:
            raise NetError(NetErrorCode.AUTH, "the host's access token could not be opened") from None
        return {
            ACCESS_ID_HEADER: token.client_id,
            ACCESS_SECRET_HEADER: token.client_secret.get_secret_value(),
        }

    async def _key_header(self) -> dict[str, str]:
        if self._model_key is None:
            return {}
        try:
            secret = await self._model_key()
        except SourceError:
            raise NetError(NetErrorCode.AUTH, "the host's key could not be opened") from None
        return {"Authorization": f"Bearer {secret.get_secret_value()}"}


def clean_name(value: object) -> str | None:
    """A model name the host gave: 1 to 200 characters, none a control character; else ``None``."""
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_MODEL_NAME_CHARS or _CONTROL.search(value):
        return None
    return value


def _context(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_CONTEXT:
        return None
    return value


def _finite(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
