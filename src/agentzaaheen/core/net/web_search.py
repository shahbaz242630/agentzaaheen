"""Web search through an outside search service with our own key: Exa or Tavily (F15, after slice 3).

``web.search`` first asked only our own SearXNG on our server (ADR-SEC-014, :meth:`ModelClient.search`).
The owner approved two outside services on their free tiers, tried first: Exa, then Tavily. Each is
one POST of the search words to that service's one fixed https address, with its key, and nothing
else is sent: no page, no file, no customer data.

Each call follows the same rules as our own search:

- the words are 1 to 200 plain characters (:func:`check_query`), checked before anything is sent;
- the host is fixed (``api.exa.ai`` / ``api.tavily.com``): no other host, no plain http, no
  redirects, no proxy settings from the environment;
- the key is asked for once per call and kept nowhere;
- the answer is size-capped and the whole call has one deadline;
- at most 8 results come back, https links only, trimmed (:func:`first_results`); a result's short
  excerpt is someone else's words (untrusted), like everything from the web;
- a failure carries a code and the HTTP status, never the words, a result or the key.

A search call is not retried here: the caller (the dashboard's search chain) moves on to the next
service instead, and counts each call it sends against that service's monthly allowance.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.client import decode_object, read_capped
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.model import (
    MAX_SEARCH_BYTES,
    MAX_SEARCH_RESULTS,
    SEARCH_DEADLINE_S,
    KeySource,
    SearchResult,
    check_query,
    first_results,
)
from agentzaaheen.core.sdk import SourceError, elapsed_ms, get_logger, say, span

EXA = "exa"
TAVILY = "tavily"
EXA_HOST = "api.exa.ai"
TAVILY_HOST = "api.tavily.com"
SEARCH_PATH = "/search"
_OPERATION = f"POST {SEARCH_PATH}"
EXCERPT_CHARS = 400  # what one result's excerpt may hold (the same cap as a SearXNG snippet)
_AUTH = frozenset({401, 403})
_BUSY = frozenset({429})


@dataclass(frozen=True)
class SearchService:
    """One outside search service: its fixed host, how the key is sent, what is asked, how it answers."""

    name: str
    host: str
    key_header: Callable[[SecretStr], dict[str, str]]
    body: Callable[[str], dict[str, object]]
    results: Callable[[dict[str, object]], list[SearchResult]]


def _exa_body(words: str) -> dict[str, object]:
    # "auto" lets Exa choose; highlights are the short passages of each page that match the words.
    return {
        "query": words,
        "numResults": MAX_SEARCH_RESULTS,
        "type": "auto",
        "contents": {"highlights": {"maxCharacters": EXCERPT_CHARS}},
    }


def _exa_results(payload: dict[str, object]) -> list[SearchResult]:
    raw = payload.get("results")
    if not isinstance(raw, list):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the search did not answer with results", status=200)
    return first_results(
        (item.get("url"), item.get("title"), _exa_excerpt(item)) for item in raw if isinstance(item, dict)
    )


def _exa_excerpt(item: dict[str, object]) -> str:
    """Exa's highlights joined (or the page text, if that is all it sent), at most 400 characters."""
    highlights = item.get("highlights")
    if isinstance(highlights, list):
        joined = " ... ".join(h for h in highlights if isinstance(h, str))
        if joined:
            return joined[:EXCERPT_CHARS]
    text = item.get("text")
    return text[:EXCERPT_CHARS] if isinstance(text, str) else ""


def _tavily_body(words: str) -> dict[str, object]:
    # basic costs one credit; no AI answer, no raw pages, no images: only the results.
    return {
        "query": words,
        "search_depth": "basic",
        "max_results": MAX_SEARCH_RESULTS,
        "include_answer": False,
        "include_raw_content": False,
        "include_images": False,
    }


def _tavily_results(payload: dict[str, object]) -> list[SearchResult]:
    raw = payload.get("results")
    if not isinstance(raw, list):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the search did not answer with results", status=200)
    return first_results(
        (item.get("url"), item.get("title"), item.get("content")) for item in raw if isinstance(item, dict)
    )


EXA_SERVICE = SearchService(
    name=EXA,
    host=EXA_HOST,
    key_header=lambda key: {"x-api-key": key.get_secret_value()},
    body=_exa_body,
    results=_exa_results,
)
TAVILY_SERVICE = SearchService(
    name=TAVILY,
    host=TAVILY_HOST,
    key_header=lambda key: {"Authorization": f"Bearer {key.get_secret_value()}"},
    body=_tavily_body,
    results=_tavily_results,
)


class KeyedSearch:
    """Searches one outside service (Exa or Tavily) with our key; one call at a time, never retried."""

    def __init__(
        self,
        service: SearchService,
        key: KeySource,
        *,
        deadline_s: float = SEARCH_DEADLINE_S,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if service.host not in {EXA_HOST, TAVILY_HOST}:
            raise NetError(NetErrorCode.BLOCKED, "the host is not on this client's allowlist")
        self._service = service
        self._key = key
        self._deadline_s = deadline_s
        self._transport = transport
        self._log = get_logger("agentzaaheen.net.web_search", host=service.host)

    @property
    def name(self) -> str:
        """The service's name in log lines (``exa`` or ``tavily``)."""
        return self._service.name

    async def search(self, query: str) -> list[SearchResult]:
        """At most 8 results for ``query``.

        Failures carry ``POST /search``; never the words, a result or a key.
        """
        try:
            words = check_query(query)
        except NetError as exc:
            raise exc.at(_OPERATION, 1, 1) from None
        host = self._service.host
        started = time.monotonic()
        try:
            with span(f"POST {host}", kind="client", attributes={"server.address": host}):
                raw = await self._send(words)
                try:
                    found = self._service.results(decode_object(raw))
                except RecursionError:  # absurdly nested JSON
                    raise NetError(
                        NetErrorCode.BAD_RESPONSE, "the search answer could not be read", status=200
                    ) from None
                say(
                    self._log,
                    "web_searched",
                    source=self._service.name,
                    count=len(found),
                    duration_ms=elapsed_ms(started),
                )
                return found
        except NetError as exc:
            say(
                self._log,
                "web_search_failed",
                source=self._service.name,
                code=exc.net_code.value,
                status=exc.status,
            )
            raise exc.at(_OPERATION, 1, 1) from None

    async def _send(self, words: str) -> bytes:
        """POST the words; the capped body of a 200 answer."""
        try:
            key = await self._key()
        except SourceError:
            raise NetError(NetErrorCode.AUTH, "the search key could not be opened") from None
        headers = {"Accept": "application/json", **self._service.key_header(key)}
        try:
            async with (
                asyncio.timeout(self._deadline_s),
                httpx.AsyncClient(
                    base_url=f"https://{self._service.host}",
                    timeout=httpx.Timeout(self._deadline_s, connect=5.0),
                    follow_redirects=False,
                    trust_env=False,
                    transport=self._transport,
                ) as http,
                http.stream("POST", SEARCH_PATH, json=self._service.body(words), headers=headers) as response,
            ):
                _refuse(response.status_code)
                return await read_capped(response, MAX_SEARCH_BYTES)
        except (httpx.TimeoutException, TimeoutError):
            raise NetError(NetErrorCode.TIMEOUT, "the search took too long") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the search service") from None
        except httpx.RequestError:  # e.g. a corrupt compressed body: a refusal, never a crash
            raise NetError(NetErrorCode.BAD_RESPONSE, "the search answer could not be read") from None
        finally:
            del headers, key


def _refuse(status: int) -> None:
    """Raise unless ``status`` is a plain 200; the code says whether trying again later could help."""
    if status == 200:  # only a plain OK carries a body we trust
        return
    if 300 <= status < 400:  # the 3xx range
        raise NetError(NetErrorCode.BLOCKED, "redirects are never followed", status=status)
    if status in _AUTH:
        raise NetError(NetErrorCode.AUTH, "the search service refused the key", status=status)
    if status in _BUSY:
        raise NetError(NetErrorCode.RATE_LIMITED, "the search service asked us to slow down", status=status)
    if status >= 500:  # the service's own errors
        raise NetError(NetErrorCode.SERVER_ERROR, "the search service had an error", status=status)
    raise NetError(NetErrorCode.CLIENT_ERROR, "the search service refused the request", status=status)
