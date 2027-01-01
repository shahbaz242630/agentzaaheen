"""Reading one public web page as text (F15 slice 2, ADR-SEC-013): checked, pinned, polite, capped.

No real network: a fake resolver answers names and an ``httpx.MockTransport`` plays
the sites, recording exactly what was sent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence

import httpx
import pytest

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.public import Resolver, is_public
from agentzaaheen.core.net.web_read import (
    MAX_BYTES,
    MAX_PARSED,
    MAX_TEXT,
    MAX_URL,
    USER_AGENT,
    Page,
    check_page_url,
    page_text,
    read_page,
)
from agentzaaheen.core.sdk import SourceError
from tests.integration.conftest import run
from tools.dashboard_web import AGENT_PAGE_CHARS, AGENT_PAGE_CUT, WEB_READ, page_answer, web_runs, web_tools

PUBLIC = "93.184.216.34"
HTML = (
    "<html><head><title>Status pages</title><style>.x{}</style></head><body><h1>Two pages</h1>"
    "<script>steal()</script><p>Upptime and <b>Cachet</b>.</p><div hidden>secret</div></body></html>"
)


def resolver(answers: Mapping[str, Sequence[str]] | None = None) -> Resolver:
    async def lookup(host: str) -> Sequence[str]:
        found = (answers or {}).get(host, [PUBLIC])
        if found == ["missing"]:
            raise OSError("no such name")
        return found

    return lookup


Site = Callable[[httpx.Request], httpx.Response]


def sites(
    pages: Mapping[str, httpx.Response | Site], sent: list[httpx.Request] | None = None
) -> httpx.MockTransport:
    """``pages`` by "host/path?query" ("host/robots.txt" too); anything else is a 404."""

    def handle(request: httpx.Request) -> httpx.Response:
        if sent is not None:
            sent.append(request)
        key = f"{request.headers['Host']}{request.url.raw_path.decode()}"
        page = pages.get(key, httpx.Response(404))
        return page(request) if callable(page) else page

    return httpx.MockTransport(handle)


def html(text: str = HTML, kind: str = "text/html; charset=utf-8") -> httpx.Response:
    return httpx.Response(200, headers={"Content-Type": kind}, content=text.encode("utf-8"))


def read(
    url: str, transport: httpx.MockTransport, answers: Mapping[str, Sequence[str]] | None = None
) -> Page:
    return run(read_page(url, resolver=resolver(answers), transport=transport))


def refused(
    url: str, transport: httpx.MockTransport, answers: Mapping[str, Sequence[str]] | None = None
) -> NetError:
    with pytest.raises(NetError) as caught:
        read(url, transport, answers)
    return caught.value


# ---- the address


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",
        "ftp://example.com/",
        "https://example.com:8443/",
        "https://user:pw@example.com/",
        "https://93.184.216.34/",
        "https://[::1]/",
        "https://localhost/",
        "https://printer.local/",
        "https://box.internal/",
        "https://intranet/",
        "https://example.com/a b",
        "https://example.com/" + "a" * MAX_URL,
    ],
)
def test_only_public_https_names_are_allowed(url: str) -> None:
    with pytest.raises(NetError) as caught:
        check_page_url(url)
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_a_query_is_kept_and_the_fragment_dropped() -> None:
    assert (
        check_page_url("https://Example.com/search?q=status+pages#top")
        == "https://example.com/search?q=status+pages"
    )
    assert check_page_url("https://example.com") == "https://example.com/"


@pytest.mark.parametrize(
    "private", ["10.0.0.5", "127.0.0.1", "192.168.1.1", "169.254.169.254", "::1", "fd00::1"]
)
def test_a_name_that_points_inside_a_private_network_is_refused_before_a_byte_leaves(private: str) -> None:
    sent: list[httpx.Request] = []
    error = refused("https://sneaky.example/", sites({}, sent), {"sneaky.example": [PUBLIC, private]})
    assert error.net_code is NetErrorCode.BLOCKED
    assert sent == []


def test_a_name_that_does_not_exist_is_unavailable() -> None:
    assert (
        refused("https://nope.example/", sites({}), {"nope.example": ["missing"]}).net_code
        is NetErrorCode.UNAVAILABLE
    )


# ---- what is sent


def test_the_connection_goes_to_the_checked_number_with_only_our_agent_name() -> None:
    sent: list[httpx.Request] = []
    page = read("https://example.com/status?x=1", sites({"example.com/status?x=1": html()}, sent))
    assert page.title == "Status pages"
    asked = sent[-1]
    assert asked.url.host == PUBLIC  # pinned: no second lookup
    assert asked.headers["Host"] == "example.com"
    assert asked.extensions["sni_hostname"] == "example.com"  # the certificate is checked against the name
    assert asked.headers["User-Agent"] == USER_AGENT
    assert "cookie" not in {k.lower() for k in asked.headers}
    assert "authorization" not in {k.lower() for k in asked.headers}


DEAD_V6 = "2606:4700:3035::ac43:97a2"
GOOD_V6 = "2606:4700:3034::6815:c2c"


def unreachable(dead: set[str], pages: Mapping[str, httpx.Response], tried: list[str]) -> httpx.MockTransport:
    """Numbers in ``dead`` never connect (as one of zaaheen.com's did, 5 Dec); the rest play ``pages``."""
    inner = sites(pages)

    def handle(request: httpx.Request) -> httpx.Response:
        number = request.url.host.strip("[]")
        tried.append(number)
        if number in dead:
            raise httpx.ConnectTimeout("no route", request=request)
        return inner.handle_request(request)

    return httpx.MockTransport(handle)


def test_ipv4_is_tried_first() -> None:
    tried: list[str] = []
    answers = {"example.com": [DEAD_V6, GOOD_V6, PUBLIC]}
    page = read("https://example.com/", unreachable({DEAD_V6}, {"example.com/": html()}, tried), answers)
    assert page.title == "Status pages"
    assert tried == [PUBLIC, PUBLIC]  # robots.txt, then the page: the dead IPv6 number is never waited on


def test_an_unreachable_number_is_stepped_past() -> None:
    tried: list[str] = []
    answers = {"example.com": [DEAD_V6, GOOD_V6]}
    page = read("https://example.com/", unreachable({DEAD_V6}, {"example.com/": html()}, tried), answers)
    assert page.title == "Status pages"
    assert tried == [DEAD_V6, GOOD_V6, DEAD_V6, GOOD_V6]  # robots.txt, then the page


def test_when_no_number_connects_the_read_fails_plainly() -> None:
    tried: list[str] = []
    answers = {"example.com": [DEAD_V6, PUBLIC]}
    error = refused("https://example.com/", unreachable({DEAD_V6, PUBLIC}, {}, tried), answers)
    assert error.net_code is NetErrorCode.TIMEOUT
    assert tried.count(PUBLIC) == 2  # robots.txt (no rules when unreachable), then the page


def test_a_site_that_connected_and_then_failed_is_not_asked_again() -> None:
    tried: list[str] = []

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("stalled", request=request)

    answers = {"example.com": [PUBLIC, GOOD_V6]}
    error = refused("https://example.com/", unreachable(set(), {"example.com/": broken}, tried), answers)  # type: ignore[dict-item]
    assert error.net_code is NetErrorCode.TIMEOUT
    assert tried == [PUBLIC, PUBLIC]  # robots.txt once, the page once: a sent request is never repeated


# ---- robots.txt


def test_robots_txt_is_honoured() -> None:
    robots = httpx.Response(
        200, headers={"Content-Type": "text/plain"}, content=b"User-agent: *\nDisallow: /private\n"
    )
    pages = {"example.com/robots.txt": robots, "example.com/private/a": html(), "example.com/public": html()}
    error = refused("https://example.com/private/a", sites(pages))
    assert (error.net_code, error.plain) == (
        NetErrorCode.BLOCKED,
        "the site asks robots not to read that page",
    )
    assert read("https://example.com/public", sites(pages)).title == "Status pages"


def test_no_robots_txt_sets_no_rules() -> None:
    assert read("https://example.com/", sites({"example.com/": html()})).title == "Status pages"


# ---- redirects


def test_a_redirect_is_followed_and_checked_again() -> None:
    sent: list[httpx.Request] = []
    pages = {
        "example.com/old": httpx.Response(301, headers={"Location": "https://www.example.org/new"}),
        "www.example.org/new": html(),
    }
    page = read("https://example.com/old", sites(pages, sent))
    assert page.url == "https://www.example.org/new"
    assert [r.headers["Host"] for r in sent if not r.url.path.endswith("robots.txt")] == [
        "example.com",
        "www.example.org",
    ]


@pytest.mark.parametrize(
    ("location", "answers"),
    [
        ("http://example.org/", {}),
        ("https://inside.example/", {"inside.example": ["10.1.2.3"]}),
        ("https://localhost/admin", {}),
    ],
)
def test_a_redirect_to_somewhere_not_allowed_is_refused(
    location: str, answers: Mapping[str, Sequence[str]]
) -> None:
    sent: list[httpx.Request] = []
    pages = {"example.com/go": httpx.Response(302, headers={"Location": location})}
    assert refused("https://example.com/go", sites(pages, sent), answers).net_code is NetErrorCode.BLOCKED
    assert all(r.headers["Host"] == "example.com" for r in sent)


def test_at_most_three_redirects() -> None:
    pages = {f"example.com/{n}": httpx.Response(302, headers={"Location": f"/{n + 1}"}) for n in range(5)}
    assert refused("https://example.com/0", sites(pages)).plain == "too many redirects"


# ---- what comes back


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(404), NetErrorCode.CLIENT_ERROR),
        (httpx.Response(401), NetErrorCode.PAGE_CLOSED),
        (httpx.Response(403), NetErrorCode.PAGE_CLOSED),
        (httpx.Response(429), NetErrorCode.RATE_LIMITED),
        (httpx.Response(503), NetErrorCode.SERVER_ERROR),
        (
            httpx.Response(200, headers={"Content-Type": "image/png"}, content=b"\x89PNG"),
            NetErrorCode.BAD_RESPONSE,
        ),
        (
            httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=b"%PDF"),
            NetErrorCode.BAD_RESPONSE,
        ),
        (
            httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"x" * (MAX_BYTES + 1)),
            NetErrorCode.TOO_LARGE,
        ),
    ],
)
def test_only_an_ok_text_page_within_the_cap_is_read(response: httpx.Response, code: NetErrorCode) -> None:
    assert refused("https://example.com/p", sites({"example.com/p": response})).net_code is code


def test_a_page_closed_to_us_is_not_logged_as_our_key(capsys: pytest.CaptureFixture[str]) -> None:
    refused("https://example.com/p", sites({"example.com/p": httpx.Response(403)}))
    out = capsys.readouterr()
    (line,) = [x for x in (out.out + out.err).splitlines() if "web_read_failed" in x]
    assert "net.page_closed" in line
    assert "API key" not in line


def test_html_becomes_the_text_a_reader_sees() -> None:
    title, text = page_text(HTML)
    assert title == "Status pages"
    assert text == "Two pages\n\nUpptime and Cachet."
    for hidden in ("steal()", ".x{}", "secret"):
        assert hidden not in text


def test_plain_text_and_other_charsets_are_read() -> None:
    latin = httpx.Response(
        200, headers={"Content-Type": "text/plain; charset=iso-8859-1"}, content="Café\x07".encode("latin-1")
    )
    page = read("https://example.com/t", sites({"example.com/t": latin}))
    assert page.text == "Café"  # the control character is removed


def test_a_long_page_is_cut_and_says_so() -> None:
    page = read("https://example.com/l", sites({"example.com/l": html("<p>" + "word " * 10_000 + "</p>")}))
    assert len(page.text) == MAX_TEXT
    assert page.cut


def test_a_page_with_more_code_than_is_parsed_says_it_was_cut() -> None:
    """Its text is short, so only the page's own size shows that the rest was never read."""
    code = f"<script>{'x' * MAX_PARSED}</script>"
    body = html(f"<p>Free plan.</p>{code}<p>Pro plan.</p>")
    page = read("https://example.com/a", sites({"example.com/a": body}))
    assert (page.text, page.cut) == ("Free plan.", True)
    assert "(Only the start of the page is shown.)" in page_answer(page)


def test_a_price_only_in_a_pages_hidden_data_is_not_shown() -> None:
    """Hidden data can be out of date (mem0.ai, 1 Jan 2027): an agent is given what a reader sees."""
    hidden = '<script type="application/ld+json">{"offers": [{"name": "Starter", "price": "19"}]}</script>'
    assert page_text(f"<h1>Free and custom plans</h1>{hidden}")[1] == "Free and custom plans"


def test_a_slow_site_times_out() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        import asyncio  # noqa: PLC0415

        await asyncio.sleep(1)
        return html()

    with pytest.raises(NetError) as caught:
        run(
            read_page(
                "https://example.com/",
                resolver=resolver(),
                transport=httpx.MockTransport(slow),
                deadline_s=0.05,
            )
        )
    assert caught.value.net_code is NetErrorCode.TIMEOUT


# ---- the tool


def test_the_tool_is_a_read_that_is_outbound_and_untrusted() -> None:
    spec = web_tools(search=False)[WEB_READ]
    assert (spec.level.value, spec.outbound, spec.result_trust.value, spec.output_data_class.value) == (
        "read",
        True,
        "untrusted",
        "public",
    )


def test_the_tool_takes_only_a_url_and_answers_with_the_address_to_cite() -> None:
    async def reader(url: str) -> Page:
        return Page(url=url, title="T", text="Body.", cut=True)

    tool = web_runs(reader)[WEB_READ]
    answer = asyncio.run(_called(tool, {"url": "https://example.com/a"}))
    assert answer == page_answer(Page("https://example.com/a", "T", "Body.", cut=True))
    assert "Address: https://example.com/a" in answer
    for bad in ({}, {"url": 5}, {"url": "https://a.example/", "also": 1}, {"url": ""}):
        with pytest.raises(SourceError, match="Send only url"):
            asyncio.run(_called(tool, bad))


def test_an_agent_is_handed_at_most_6000_characters_of_a_page_and_told_so() -> None:
    long = "w" * (AGENT_PAGE_CHARS + 1)

    async def reader(url: str) -> Page:
        return Page(url=url, title="T", text=long, cut=True)  # read_page kept up to 20,000

    answer = asyncio.run(_called(web_runs(reader)[WEB_READ], {"url": "https://example.com/a"}))
    assert answer.count("w") == AGENT_PAGE_CHARS
    assert answer.endswith("\n[page cut to 6,000 characters]")
    assert "Address: https://example.com/a" in answer  # the address to cite stays
    exact = page_answer(Page("https://example.com/b", "T", "w" * AGENT_PAGE_CHARS, cut=False))
    assert AGENT_PAGE_CUT not in exact  # a page that fits is not marked
    assert MAX_TEXT == 20_000  # anything else using read_page keeps its own cap


async def _called(tool: Callable[..., Awaitable[str]], args: Mapping[str, object]) -> str:
    return await tool(args, None)


def test_proxy_settings_and_cookies_from_this_machine_are_never_used(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[dict[str, object]] = []
    real = httpx.AsyncClient

    def client(**kwargs: object) -> httpx.AsyncClient:
        made.append(kwargs)
        return real(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "AsyncClient", client)
    read("https://example.com/", sites({"example.com/": html()}))
    assert made
    assert all(k["trust_env"] is False and k["follow_redirects"] is False for k in made)
    assert all("cookies" not in k for k in made)


# ---- review findings (4 Dec): a hostile page is a failed read, never a crashed run


@pytest.mark.parametrize("charset", ["undefined", "idna", "no-such-charset", "utf-32"])
def test_an_odd_or_unusable_charset_still_reads(charset: str) -> None:
    page = html("<p>Plain words.</p>", kind=f"text/html; charset={charset}")
    assert (
        "Plain words." in read("https://example.com/c", sites({"example.com/c": page})).text
        or charset == "utf-32"
    )


def test_a_corrupt_compressed_body_is_a_failed_read() -> None:
    sent: list[httpx.Request] = []
    corrupt = httpx.Response(
        200,
        headers={"Content-Type": "text/html", "Content-Encoding": "gzip"},
        stream=httpx.ByteStream(b"not gzip"),
    )
    error = refused("https://example.com/z", sites({"example.com/z": corrupt}, sent))
    assert error.net_code is NetErrorCode.BAD_RESPONSE
    assert sent[-1].headers["Accept-Encoding"] == "identity"


def test_anything_unexpected_is_a_failed_read() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("a bug in a library")

    assert refused("https://example.com/", httpx.MockTransport(broken)).net_code is NetErrorCode.BAD_RESPONSE


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/a\x00b",
        "https://example.com/a\x7fb",
        "https://example.com/?q=\x01",
        "https://a..com/",
        "https://[not-closed/",
    ],
)
def test_control_characters_and_empty_labels_are_refused(url: str) -> None:
    with pytest.raises(NetError) as caught:
        check_page_url(url)
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_an_international_name_is_sent_in_its_ascii_form() -> None:
    assert check_page_url("https://bücher.example/") == "https://xn--bcher-kva.example/"
    with pytest.raises(NetError):
        check_page_url("https://" + "a" * 64 + ".example/")


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::7f00:1",
        "64:ff9b::a00:1",
        "::ffff:10.0.0.1",
        "2002:a00:1::1",
        "2001:0:4136:e378::1",
        "100.64.0.1",
        "0.0.0.0",  # noqa: S104  # an address a name may answer with, never a bind
    ],
)
def test_addresses_that_wrap_a_private_number_are_refused(address: str) -> None:
    assert (
        refused("https://wrap.example/", sites({}), {"wrap.example": [address]}).net_code
        is NetErrorCode.BLOCKED
    )


def test_a_hidden_part_never_hides_the_rest_of_the_page() -> None:
    _, text = page_text("<div hidden><p>secret</p></div><p>Visible.</p><head><p>After an unclosed head.</p>")
    assert "secret" not in text
    assert "Visible." in text
    assert "After an unclosed head." in text


def test_a_broken_robots_txt_means_read_nothing_for_now() -> None:
    pages = {"example.com/robots.txt": httpx.Response(503), "example.com/": html()}
    assert refused("https://example.com/", sites(pages)).plain == "the site asks robots not to read that page"


def test_a_public_number_written_as_mapped_ipv6_is_judged_on_its_ipv4() -> None:
    assert is_public("::ffff:93.184.216.34")
    assert not is_public("::ffff:192.168.0.1")


def test_a_name_the_resolver_cannot_encode_is_not_found() -> None:
    async def lookup(host: str) -> Sequence[str]:
        raise UnicodeError("label too long")

    with pytest.raises(NetError) as caught:
        run(read_page("https://example.com/", resolver=lookup, transport=sites({})))
    assert caught.value.net_code is NetErrorCode.UNAVAILABLE


def test_a_corrupt_body_says_the_answer_could_not_be_read() -> None:
    corrupt = httpx.Response(
        200,
        headers={"Content-Type": "text/html", "Content-Encoding": "gzip"},
        stream=httpx.ByteStream(b"not gzip at all"),
    )
    error = refused("https://example.com/z", sites({"example.com/z": corrupt}))
    assert error.plain == "the site's answer could not be read"
