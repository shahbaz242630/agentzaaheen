"""The model client: one chat request, or one meaning request, to an OpenAI-compatible model server.

The only POST in the core (ADR-024). It may reach:

- our own machine at ``http://127.0.0.1:<port>`` (llama.cpp on the laptop or
  the server itself; loopback never leaves the machine), or
- a named host on this client's allowlist over https (the caller's resolved
  model host, ADR-046; the core names no host of its own).

Each request names the model by the host's own **upstream name** (``model``):
llama-server ignores it, but Ollama, vLLM and LM Studio need the real one.

A model host may sit behind Cloudflare Access, which refuses every request
without the laptop's service token. With ``access``, the token is opened fresh
for each call (so a replaced token is used at once and nothing keeps a copy)
and sent as Cloudflare's two headers; it is never sent over plain http (it
only means anything through the tunnel). A token that cannot be opened ends the
call as ``net.auth`` before anything is sent. The model itself answers only
calls that carry its own key: with ``model_key``, that key is opened the same
way for each call and sent as ``Authorization: Bearer``. The key (``model_key``
or ``api_key``) may go over plain http, but only to ``127.0.0.1`` with a port:
loopback never leaves the machine (ADR-046 slice 3's rule, as in
:mod:`~agentzaaheen.core.net.model_probe`). Our server's own llama-servers
answer only calls that carry it. The one other plain-http address is
``http://host.docker.internal:<port>`` (ADR-SEC-018 §6): the bundle's app, in
Docker, reaching a model server or SearXNG running natively on the same
machine. It is accepted only inside a container whose default-route gateway
is known (``core.net.host_gateway``), and every request then goes to that
gateway's number itself, never to whatever the name looks up to, so neither
the key nor the words can go anywhere but the machine the container runs on.
The Access token never goes over plain http, to either.

The answer is asked for as a stream (``stream: true``). Cloudflare drops a
request whose answer has not started within about 100 seconds, and a long
prompt on the server's CPU takes minutes to read. Streamed, llama.cpp sends its
headers as soon as it starts reading the prompt and a ``:`` ping every 30
seconds until the first word, so the call stays open. The pieces are joined here
and the caller still gets one text. A server that ignores ``stream`` and sends
one JSON answer is accepted too. While the dashboard chat streams an answer to
the page, each piece is also passed to ``core.sdk.heard`` as it is read (the
whole answer at once from a server that sent one JSON answer); with nobody
listening that does nothing.

Redirects are refused, the answer is size-capped, a stream must end with
``[DONE]`` (one cut off part way is refused, never half-used), the whole call
has one deadline, and a failure carries a code, never the prompt, the answer or
a key. A model call is not retried: on a CPU it can take a minute, and the
person asking can simply ask again.

:meth:`ModelClient.embed` asks the same server for the meaning of some texts
(``/v1/embeddings``, F12 slice 3): one list of numbers per text, used to find
passages that mean what a question means even in other words. Behind a tunnel
that path may go to a separate meaning model; the same token and key go
with it, under the same rules. The answer is not streamed (it is quick), and it
must hold exactly one finite list of the same length (1 to 2,000 numbers) per
text, in order.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol, Self
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.client import (
    NetPolicy,
    check_host,
    decode_object,
    read_capped,
    refuse_status,
)
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.host_gateway import HOST_GATEWAY_NAME, GatewaySource, is_this_machine, this_machine
from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.sdk import (
    ModelUsage,
    SourceError,
    elapsed_ms,
    get_logger,
    heard,
    say,
    span,
    usage_of,
    used,
)

LOOPBACK = "127.0.0.1"
MAX_MODEL_NAME_CHARS = 200  # an upstream model name (``qwen3:8b``, ``Qwen/Qwen3-8B``), as a host row keeps it
CHAT_PATH = "/v1/chat/completions"
_OPERATION = f"POST {CHAT_PATH}"
EMBED_PATH = "/v1/embeddings"
_EMBED_OPERATION = f"POST {EMBED_PATH}"
MAX_EMBED_TEXTS = 32  # texts in one meaning request
MAX_EMBED_NUMBERS = 2_000  # numbers in one meaning: the most a model host's Test accepts (ADR-046)
# A meaning answer: 32 texts of up to 2,000 numbers, each at most ~40 bytes as JSON text with its comma
# and spaces ("-1.2345678901234567e-05, "): about 2.5 MB. A bigger answer is refused, never half-read.
MAX_EMBED_BYTES = MAX_EMBED_TEXTS * MAX_EMBED_NUMBERS * 40
SEARCH_PATH = "/search"  # our own SearXNG on the model host, through the tunnel (F15 slice 3, ADR-SEC-014)
_SEARCH_OPERATION = f"GET {SEARCH_PATH}"
SEARCH_DEADLINE_S = 20.0
MAX_SEARCH_BYTES = 2 * 1024 * 1024
MAX_SEARCH_RESULTS = 8
MAX_QUERY_CHARS = 200
SEARXNG = "searxng"  # the name our own search goes by in log lines
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
ACCESS_ID_HEADER = "CF-Access-Client-Id"
ACCESS_SECRET_HEADER = "CF-Access-Client-Secret"  # noqa: S105  # nosec B105  # a header name, not a secret
STREAM_TYPE = "text/event-stream"
_SCHEMA_REFUSED = frozenset({400, 422})  # what a server says to a request it does not understand
_DATA = b"data:"
_DONE = b"[DONE]"


@dataclass(frozen=True)
class SearchResult:
    """One search result: someone else's words (title and snippet) and a public https address."""

    title: str
    url: str
    snippet: str


def _plain_https(url: str) -> bool:
    """A plain public-looking https address: ASCII, no spaces or control characters, a host, no user part.

    (``web.read`` checks and pins any address again before reading it; this keeps odd ones out of what the
    agent is shown, so a result can never add lines of its own.)
    """
    if len(url) > 512 or not url.isascii() or any(ch.isspace() for ch in url) or _CONTROL.search(url):
        return False
    parts = urlsplit(url)
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and parts.username is None
        and "@" not in parts.netloc
    )


def check_query(query: str) -> str:
    """The words to search for, trimmed: 1 to :data:`MAX_QUERY_CHARS` plain characters, else ``BLOCKED``."""
    words = query.strip()
    if not 1 <= len(words) <= MAX_QUERY_CHARS or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in words):
        raise NetError(NetErrorCode.BLOCKED, "a search is 1 to 200 plain characters")
    return words


def first_results(items: Iterable[tuple[object, object, object]]) -> list[SearchResult]:
    """The first :data:`MAX_SEARCH_RESULTS` usable ``(url, title, snippet)`` items: https only, each once.

    Every search provider's answer goes through here, so the same rules hold for all of them: odd
    addresses are left out, control characters are removed, a title is at most 200 characters and a
    snippet at most 400. What is kept is still someone else's words (untrusted).
    """
    found: list[SearchResult] = []
    for url, title, snippet in items:
        if not isinstance(url, str) or not _plain_https(url):
            continue
        if any(r.url == url for r in found):
            continue
        found.append(
            SearchResult(
                title=_CONTROL.sub("", title if isinstance(title, str) else "").strip()[:200],
                url=url,
                snippet=_CONTROL.sub(" ", snippet if isinstance(snippet, str) else "").strip()[:400],
            )
        )
        if len(found) == MAX_SEARCH_RESULTS:
            break
    return found


def search_results(payload: dict[str, object]) -> list[SearchResult]:
    """The first :data:`MAX_SEARCH_RESULTS` usable results of a SearXNG JSON answer (https links only)."""
    raw = payload.get("results")
    if not isinstance(raw, list):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the search did not answer with results")
    return first_results(
        (item.get("url"), item.get("title"), item.get("content")) for item in raw if isinstance(item, dict)
    )


class AccessToken(Protocol):
    """A Cloudflare Access service token (the policy layer's ``ServiceToken`` in real use)."""

    @property
    def client_id(self) -> str:
        """The token's Client ID (``….access``)."""
        ...

    @property
    def client_secret(self) -> SecretStr:
        """The token's Client Secret."""
        ...


AccessSource = Callable[[], Awaitable[AccessToken]]
KeySource = Callable[[], Awaitable[SecretStr]]


def check_model_url(base_url: str, allowed_hosts: frozenset[str], *, gateway: str | None = None) -> str:
    """Return the cleaned base url, or raise ``NetError(BLOCKED)``.

    Plain http is allowed only to ``127.0.0.1`` with an explicit port, or to ``host.docker.internal``
    with an explicit port when ``gateway`` (this container's default-route gateway) is known; anything
    else must be https to a named, allowlisted host.
    """
    parts = urlsplit(base_url)
    if parts.username is not None or parts.password is not None:
        raise NetError(NetErrorCode.BLOCKED, "credentials are never put in a url")
    if parts.query or parts.fragment or parts.path.strip("/"):
        raise NetError(NetErrorCode.BLOCKED, "a model url is just a scheme, host and port")
    if parts.scheme == "http":
        try:
            port = parts.port
        except ValueError:
            raise NetError(NetErrorCode.BLOCKED, "the port is not a number") from None
        if port is not None and parts.hostname == HOST_GATEWAY_NAME and gateway is not None:
            return f"http://{HOST_GATEWAY_NAME}:{port}"
        if parts.hostname != LOOPBACK or port is None:
            raise NetError(NetErrorCode.BLOCKED, "plain http is only for 127.0.0.1 with a port")
        return f"http://{LOOPBACK}:{port}"
    if parts.scheme != "https":
        raise NetError(NetErrorCode.BLOCKED, "only https (or http to 127.0.0.1) is allowed")
    if parts.port is not None and parts.port != 443:
        raise NetError(NetErrorCode.BLOCKED, "only the default https port is allowed")
    host = check_host(parts.hostname, NetPolicy(allowed_hosts=allowed_hosts))
    return f"https://{host}"


def check_model_name(model: str) -> str:
    """The upstream model name to send: 1 to 200 characters, none a control character; else ``BLOCKED``."""
    if not 1 <= len(model) <= MAX_MODEL_NAME_CHARS or _CONTROL.search(model):
        raise NetError(NetErrorCode.BLOCKED, "a model name is 1 to 200 plain characters")
    return model


def _target(base: str, gateway: str | None) -> str:
    """Where requests go: ``base`` itself, or for ``host.docker.internal`` the gateway's number (pinned)."""
    parts = urlsplit(base)
    if parts.hostname == HOST_GATEWAY_NAME and gateway is not None:
        return f"http://{ipaddress.ip_address(gateway)}:{parts.port}"
    return base


class ModelClient:
    """Asks one OpenAI-compatible server for one chat completion at a time."""

    def __init__(  # noqa: PLR0913  # each is a separate, explicit knob
        self,
        base_url: str,
        *,
        model: str,
        allowed_hosts: frozenset[str] = frozenset(),
        api_key: SecretStr | None = None,
        access: AccessSource | None = None,
        model_key: KeySource | None = None,
        timeout_s: float = 180.0,
        max_response_bytes: int = 1024 * 1024,
        transport: httpx.AsyncBaseTransport | None = None,
        gateway: GatewaySource = this_machine,
        resolver: Resolver = resolve,
    ) -> None:
        number = gateway() if urlsplit(base_url).hostname == HOST_GATEWAY_NAME else None
        self._base = check_model_url(base_url, allowed_hosts, gateway=number)
        self._target = _target(self._base, number)  # what requests connect to; ``_base`` names it in logs
        self._resolver = resolver
        self._model = check_model_name(model)
        if access is not None and urlsplit(self._base).scheme == "http":
            # Cloudflare's token only means anything through the tunnel: never over plain http.
            raise NetError(NetErrorCode.BLOCKED, "the access token is never sent over plain http")
        if api_key is not None and model_key is not None:
            raise NetError(NetErrorCode.BLOCKED, "the model key comes from one place only")
        self._access = access
        self._model_key = model_key
        self._limit = max_response_bytes
        self._deadline_s = timeout_s  # the whole call; httpx's own timeout is per read
        headers = {"Accept": "application/json"}
        if api_key is not None:
            headers["Authorization"] = f"Bearer {api_key.get_secret_value()}"
        self._http = httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._log = get_logger("agentzaaheen.net.model", host=urlsplit(self._base).hostname)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection pool."""
        await self._http.aclose()

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        """Send ``messages``; return the assistant's text. Failures carry ``POST /v1/chat/completions``."""
        return await self._chat(self._chat_body(messages, max_tokens, temperature))

    async def chat_json(
        self,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, object],
        *,
        max_tokens: int,
        temperature: float,
    ) -> str:
        """As :meth:`chat`, with the server held to ``schema``: it can only write JSON of that shape.

        A server that refuses the request for it (not every one knows ``response_format``) is asked once
        more without; the caller checks the answer either way.
        """
        body = self._chat_body(messages, max_tokens, temperature)
        form = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}
        try:
            return await self._chat({**body, "response_format": form})
        except NetError as exc:
            if exc.status not in _SCHEMA_REFUSED:
                raise
            return await self._chat(body)

    def _chat_body(
        self, messages: Sequence[Mapping[str, str]], max_tokens: int, temperature: float
    ) -> dict[str, object]:
        return {
            "model": self._model,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            # The last piece then carries the answer's counts (``usage``), so a local run counts its tokens.
            "stream_options": {"include_usage": True},
        }

    async def _chat(self, body: dict[str, object]) -> str:
        """One question sent and its answer read, logged and in its own span."""
        host = urlsplit(self._base).hostname or ""
        started = time.monotonic()
        try:
            with span(f"POST {host}", kind="client", attributes={"server.address": host}):
                answer = await self._ask(body)
                say(self._log, "model_answered", duration_ms=elapsed_ms(started))
                return answer
        except NetError as exc:
            say(self._log, "model_call_failed", code=exc.net_code.value, status=exc.status)
            raise exc.at(_OPERATION, 1, 1) from None

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """The meaning of each of ``texts`` (1 to ``MAX_EMBED_TEXTS``), in order, as lists of one length.

        Failures carry ``POST /v1/embeddings``; never the texts, the numbers or a key.
        """
        if not 1 <= len(texts) <= MAX_EMBED_TEXTS:
            raise NetError(NetErrorCode.BLOCKED, "a meaning request holds 1 to 32 texts").at(
                _EMBED_OPERATION, 1, 1
            )
        body: dict[str, object] = {"model": self._model, "input": list(texts)}
        host = urlsplit(self._base).hostname or ""
        started = time.monotonic()
        try:
            with span(f"POST {host}", kind="client", attributes={"server.address": host}):
                raw = await self._post(EMBED_PATH, body, MAX_EMBED_BYTES)
                meanings = _meanings(decode_object(raw), len(texts))
                say(self._log, "model_embedded", count=len(texts), duration_ms=elapsed_ms(started))
                return meanings
        except NetError as exc:
            say(self._log, "model_embed_failed", code=exc.net_code.value, status=exc.status)
            raise exc.at(_EMBED_OPERATION, 1, 1) from None

    async def search(self, query: str) -> list[SearchResult]:
        """Our own web search on the server (F15 slice 3, ADR-SEC-014): at most 8 results, https links only.

        Only the Cloudflare Access token goes with it (never the model's key). Failures carry
        ``GET /search``; never the query, a result or a key.
        """
        try:
            words = check_query(query)
        except NetError as exc:
            raise exc.at(_SEARCH_OPERATION, 1, 1) from None
        host = urlsplit(self._base).hostname or ""
        started = time.monotonic()
        params = {"q": words, "format": "json", "safesearch": "1"}
        try:
            with span(f"GET {host}", kind="client", attributes={"server.address": host}):
                await self._on_this_machine()
                headers = await self._access_headers()
                try:
                    async with (
                        asyncio.timeout(SEARCH_DEADLINE_S),
                        self._http.stream(
                            "GET", self._target + SEARCH_PATH, params=params, headers=headers
                        ) as response,
                    ):
                        refuse_status(response.status_code)
                        raw = await read_capped(response, MAX_SEARCH_BYTES)
                except (httpx.TimeoutException, TimeoutError):
                    raise NetError(NetErrorCode.TIMEOUT, "the search took too long") from None
                except httpx.TransportError:
                    raise NetError(NetErrorCode.UNAVAILABLE, "could not reach our search") from None
                except httpx.RequestError:  # e.g. a corrupt compressed body: a refusal, never a crash
                    raise NetError(NetErrorCode.BAD_RESPONSE, "the search answer could not be read") from None
                try:
                    found = search_results(decode_object(raw))
                except RecursionError:  # absurdly nested JSON
                    raise NetError(NetErrorCode.BAD_RESPONSE, "the search answer could not be read") from None
                say(
                    self._log,
                    "web_searched",
                    source=SEARXNG,
                    count=len(found),
                    duration_ms=elapsed_ms(started),
                )
                return found
        except NetError as exc:
            say(self._log, "web_search_failed", source=SEARXNG, code=exc.net_code.value, status=exc.status)
            raise exc.at(_SEARCH_OPERATION, 1, 1) from None

    async def _post(self, path: str, body: dict[str, object], limit: int) -> bytes:
        """One plain (not streamed) POST to ``path``; the capped body of a 200 answer."""
        await self._on_this_machine()
        headers = await self._access_headers() | await self._key_header()
        try:
            async with (
                asyncio.timeout(self._deadline_s),
                self._http.stream("POST", self._target + path, json=body, headers=headers) as response,
            ):
                refuse_status(response.status_code)
                return await read_capped(response, limit)
        except (httpx.TimeoutException, TimeoutError):
            raise NetError(NetErrorCode.TIMEOUT, "the model took too long") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the model server") from None

    async def _ask(self, body: dict[str, object]) -> str:
        await self._on_this_machine()
        headers = await self._access_headers() | await self._key_header()
        try:
            url = self._target + CHAT_PATH
            async with (
                asyncio.timeout(self._deadline_s),
                self._http.stream("POST", url, json=body, headers=headers) as response,
            ):
                refuse_status(response.status_code)
                if response.headers.get("Content-Type", "").startswith(STREAM_TYPE):
                    return await _read_stream(response, self._limit)
                raw = await read_capped(response, self._limit)
        except (httpx.TimeoutException, TimeoutError):
            raise NetError(NetErrorCode.TIMEOUT, "the model took too long") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the model server") from None
        payload = decode_object(raw)
        answer = _first_answer(payload)
        heard(answer)  # a server that does not stream: the whole answer is its one piece
        _counted(usage_of(payload))
        return answer

    async def _on_this_machine(self) -> None:
        """For ``host.docker.internal``, before each call: the name must still mean the gateway (§6).

        Requests go to the gateway's number whatever the name says; this keeps the address the owner
        tested (the Test's probe follows the name) and the one the calls reach the same machine.
        """
        if self._target == self._base:
            return
        try:
            numbers = await self._resolver(HOST_GATEWAY_NAME)
        except (OSError, UnicodeError):
            raise NetError(NetErrorCode.UNAVAILABLE, "the name could not be found") from None
        if not is_this_machine(numbers, urlsplit(self._target).hostname):
            raise NetError(
                NetErrorCode.BLOCKED, "host.docker.internal is not the machine this container runs on"
            )

    async def _access_headers(self) -> dict[str, str]:
        """Cloudflare's two headers for this one call, or none without ``access``."""
        if self._access is None:
            return {}
        try:
            token = await self._access()
        except SourceError:
            raise NetError(NetErrorCode.AUTH, "the server access token could not be opened") from None
        return {
            ACCESS_ID_HEADER: token.client_id,
            ACCESS_SECRET_HEADER: token.client_secret.get_secret_value(),
        }

    async def _key_header(self) -> dict[str, str]:
        """The model's own key for this one call, or none without ``model_key``."""
        if self._model_key is None:
            return {}
        try:
            key = await self._model_key()
        except SourceError:
            raise NetError(NetErrorCode.AUTH, "the server model key could not be opened") from None
        return {"Authorization": f"Bearer {key.get_secret_value()}"}


async def _read_stream(response: httpx.Response, limit: int) -> str:
    """Join a streamed answer's pieces; refuse it if it is over ``limit`` bytes or never says ``[DONE]``."""
    pieces: list[str] = []
    counts: list[ModelUsage] = []  # the counts a piece carried (the last piece, asked with include_usage)
    pending = b""
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise NetError(NetErrorCode.TOO_LARGE, "the response is over the size cap", status=200)
        *lines, pending = (pending + chunk).split(b"\n")
        for line in lines:
            if _take_line(line.strip(), pieces, counts):
                _counted(counts[-1] if counts else None)
                return "".join(pieces)
    if _take_line(pending.strip(), pieces, counts):
        _counted(counts[-1] if counts else None)
        return "".join(pieces)
    raise NetError(NetErrorCode.BAD_RESPONSE, "the answer stopped before it finished", status=200)


def _counted(usage: ModelUsage | None) -> None:
    """Pass a whole answer's counts on (``core.sdk.used``), when its server sent them."""
    if usage is not None:
        used(usage)


def _take_line(line: bytes, pieces: list[str], counts: list[ModelUsage]) -> bool:
    """Add one stream line's text to ``pieces``, its counts to ``counts``; ``True`` once it says ``[DONE]``.

    Blank lines end an event, ``:`` lines are pings, and lines other than
    ``data:`` (``event:``, ``id:``) carry nothing we use.
    """
    if not line.startswith(_DATA):
        return False
    data = line.removeprefix(_DATA).strip()
    if data == _DONE:
        return True
    try:
        event = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise NetError(NetErrorCode.BAD_RESPONSE, "a piece of the answer is not JSON", status=200) from None
    if not isinstance(event, dict):
        raise NetError(NetErrorCode.BAD_RESPONSE, "a piece of the answer is not a JSON object", status=200)
    if "error" in event:
        raise NetError(NetErrorCode.SERVER_ERROR, "the model stopped with an error", status=200)
    if (usage := usage_of(event)) is not None:
        counts.append(usage)
    choices = event.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        delta = choices[0].get("delta")
        if isinstance(delta, dict) and isinstance(delta.get("content"), str):
            pieces.append(str(delta["content"]))
            heard(pieces[-1])  # to the chat's page as it is written, if it streams (never logged)
    return False  # a role, progress, reasoning or finish piece has no answer text


def _first_answer(payload: dict[str, object]) -> str:
    choices = payload.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            return str(message["content"])
    raise NetError(NetErrorCode.BAD_RESPONSE, "the answer has no message text", status=200)


def _meanings(payload: dict[str, object], count: int) -> list[list[float]]:
    """``count`` lists of finite numbers, all one length, in the order asked; else ``BAD_RESPONSE``."""
    data = payload.get("data")
    if not isinstance(data, list) or len(data) != count:
        raise NetError(
            NetErrorCode.BAD_RESPONSE, "the meaning answer has the wrong number of items", status=200
        )
    by_index: dict[int, list[float]] = {}
    for item in data:
        index = item.get("index") if isinstance(item, dict) else None
        numbers = item.get("embedding") if isinstance(item, dict) else None
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or not 0 <= index < count
            or index in by_index
        ):
            raise NetError(
                NetErrorCode.BAD_RESPONSE, "the meaning answer's items are out of order", status=200
            )
        if (
            not isinstance(numbers, list)
            or not 1 <= len(numbers) <= MAX_EMBED_NUMBERS
            or not all(_finite(n) for n in numbers)
        ):
            raise NetError(NetErrorCode.BAD_RESPONSE, "a meaning is not a list of numbers", status=200)
        by_index[index] = [float(n) for n in numbers]
    meanings = [by_index[i] for i in range(count)]
    if len({len(m) for m in meanings}) != 1:
        raise NetError(NetErrorCode.BAD_RESPONSE, "the meanings are not all one length", status=200)
    return meanings


def _finite(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
