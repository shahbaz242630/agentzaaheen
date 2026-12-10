"""The backup's alert ping to Healthchecks (tools.bundle_ping): what it sends, where, what it never says."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from tools import bundle_ping
from tools.bundle_ping import PingError, check_address, read_address

CHECK = "0f0f0f0f-1111-4222-8333-444444444444"  # made up
ADDRESS = f"https://hc-ping.example/{CHECK}"


def put_address(data: Path, text: str) -> None:
    (data / "config").mkdir(parents=True, exist_ok=True)
    (data / "config" / "backup-ping.txt").write_text(text, encoding="utf-8")


def use_answers(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[httpx.Request], httpx.Response]
) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer(request)

    def client() -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)

    monkeypatch.setattr(bundle_ping, "new_client", client)
    return seen


@pytest.mark.parametrize(
    ("kind", "path"),
    [("start", f"/{CHECK}/start"), ("success", f"/{CHECK}"), ("fail", f"/{CHECK}/fail")],
)
def test_each_kind_goes_to_its_documented_endpoint_and_only_the_host_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str, path: str
) -> None:
    put_address(tmp_path, f"# the backup's check\n{ADDRESS}/\n")
    seen = use_answers(monkeypatch, lambda _: httpx.Response(200, text="OK"))
    assert bundle_ping.main([kind], data=tmp_path) == 0
    assert [(r.method, r.url.host, r.url.path) for r in seen] == [("GET", "hc-ping.example", path)]
    said = capsys.readouterr().err
    assert "told Healthchecks at hc-ping.example" in said
    assert CHECK not in said


def test_a_slug_check_made_on_the_spot_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_address(tmp_path, "https://hc-ping.example:8443/ping-key_1/nightly-backup\n")
    seen = use_answers(monkeypatch, lambda _: httpx.Response(201, text="Created"))
    assert bundle_ping.main(["success"], data=tmp_path) == 0
    assert str(seen[0].url) == "https://hc-ping.example:8443/ping-key_1/nightly-backup"


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (httpx.Response(200, text="OK (not found)"), "answered 'OK (not found)'"),
        (httpx.Response(200, text="<html>sign in</html>"), "answered '<html>sign in</html>'"),
        (httpx.Response(404, text="not found"), "answered 404 (not found)"),
        (httpx.Response(429, text=""), "answered 429 (no reason given)"),
        (httpx.Response(302, headers={"location": "https://elsewhere.example/"}), "a redirect, not followed"),
    ],
)
def test_a_refused_ping_is_said_without_the_address_and_fails_only_itself(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: httpx.Response,
    why: str,
) -> None:
    put_address(tmp_path, ADDRESS)
    seen = use_answers(monkeypatch, lambda _: answer)
    assert bundle_ping.main(["fail"], data=tmp_path) == 1
    assert len(seen) == 1  # no redirect followed, no retry after an answer
    said = capsys.readouterr().err
    assert why in said
    assert "could not tell Healthchecks that the backup FAILED" in said
    assert "The backup itself is not affected" in said
    assert "Healthchecks alerts you by itself" in said
    assert CHECK not in said


@pytest.mark.parametrize(
    ("error", "why"),
    [
        (httpx.ConnectTimeout("slow"), "hc-ping.example did not answer in time"),
        (httpx.ConnectError("refused"), "hc-ping.example could not be reached (ConnectError)"),
    ],
)
def test_a_network_error_is_tried_once_more_then_said(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: httpx.HTTPError,
    why: str,
) -> None:
    put_address(tmp_path, ADDRESS)

    def answer(_: httpx.Request) -> httpx.Response:
        raise error

    seen = use_answers(monkeypatch, answer)
    assert bundle_ping.main(["success"], data=tmp_path) == 1
    assert len(seen) == 2
    said = capsys.readouterr().err
    assert why in said
    assert CHECK not in said


def test_a_retry_that_gets_through_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_address(tmp_path, ADDRESS)
    answers: list[httpx.Response | None] = [None, httpx.Response(200, text="OK")]

    def answer(_: httpx.Request) -> httpx.Response:
        given = answers.pop(0)
        if given is None:
            raise httpx.ReadTimeout("slow")
        return given

    use_answers(monkeypatch, answer)
    assert bundle_ping.main(["success"], data=tmp_path) == 0


@pytest.mark.parametrize("kind", ["success", "fail"])
def test_with_no_address_nothing_is_sent_and_the_end_of_a_backup_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    seen = use_answers(monkeypatch, lambda _: httpx.Response(200, text="OK"))
    assert bundle_ping.main([kind], data=tmp_path) == 0
    assert seen == []
    assert "no alert ping is set up (config/backup-ping.txt is not there)" in capsys.readouterr().err


def test_with_no_address_the_start_says_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    use_answers(monkeypatch, lambda _: httpx.Response(200, text="OK"))
    assert bundle_ping.main(["start"], data=tmp_path) == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(("kind", "says"), [("start", False), ("fail", True)])
def test_a_copy_in_standby_pings_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    says: bool,  # a test parameter
) -> None:
    put_address(tmp_path, ADDRESS)
    (tmp_path / "standby").write_text("standby\n", encoding="utf-8")
    seen = use_answers(monkeypatch, lambda _: httpx.Response(200, text="OK"))
    assert bundle_ping.main([kind], data=tmp_path) == 0
    assert seen == []
    assert ("this copy is in standby" in capsys.readouterr().err) is says


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (f"http://hc-ping.example/{CHECK}", "must start with https://"),
        (f"https://user:pw@hc-ping.example/{CHECK}", "no user name or password"),
        ("https:///nohost", "no user name or password"),
        (f"https://hc-ping.example/{CHECK}?x=1", "nothing after its path"),
        (f"https://hc-ping.example/{CHECK}#x", "nothing after its path"),
        ("https://hc-ping.example:port/x", "port that is not a number"),
        ("https://hc-ping.example/", "must be the check's ping URL"),
        ("https://hc-ping.example/a b", "must be the check's ping URL"),
        ("https://hc-ping.example/a%20b", "must be the check's ping URL"),
    ],
)
def test_an_address_that_is_not_a_plain_https_ping_url_is_refused_without_quoting_it(
    text: str, why: str
) -> None:
    with pytest.raises(PingError, match=why) as caught:
        check_address(text)
    assert text not in str(caught.value)
    assert CHECK not in str(caught.value)


def test_the_default_port_is_dropped_and_repr_hides_the_path() -> None:
    address = check_address(f"https://hc-ping.example:443/{CHECK}")
    assert address.url == ADDRESS
    assert address.host == "hc-ping.example"
    assert CHECK not in repr(address)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("", "exactly one line"),
        ("# only a note\n", "exactly one line"),
        (f"{ADDRESS}\n{ADDRESS}\n", "exactly one line"),
        ("x" * 5000, "too big"),
    ],
)
def test_a_ping_file_that_is_not_one_address_is_refused(tmp_path: Path, text: str, why: str) -> None:
    put_address(tmp_path, text)
    with pytest.raises(PingError, match=why):
        read_address(tmp_path)


def test_an_unusable_file_is_a_failed_ping_not_a_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put_address(tmp_path, "not a url\n")
    assert bundle_ping.main(["success"], data=tmp_path) == 1
    assert "must start with https://" in capsys.readouterr().err


def test_the_real_client_follows_no_redirect_and_has_short_time_limits() -> None:
    with bundle_ping.new_client() as client:
        assert client.follow_redirects is False
        assert client.timeout.connect == 5.0
        assert client.timeout.read == 10.0
