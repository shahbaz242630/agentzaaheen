"""The site address check and the two sites (ADR-042 §8, slice 5): what an owner may type, which host."""

from __future__ import annotations

import pytest

from agentzaaheen.core.auth import (
    LOCAL_RP_ID,
    Site,
    SiteAddressError,
    Sites,
    current_site,
    is_local,
    site_address,
    site_of,
    through,
)
from agentzaaheen.core.auth.sites import PROBLEMS
from agentzaaheen.core.policy import SiteVerdict

LOCAL = Site(origin="http://localhost:8765")


@pytest.mark.parametrize(
    ("typed", "address"),
    [
        ("https://team.example.com", "https://team.example.com"),
        ("  https://Team.Example.COM/  ", "https://team.example.com"),
        ("HTTPS://team.example.com", "https://team.example.com"),
        ("https://team.example.com:443", "https://team.example.com"),
        ("https://team.example.com:8443", "https://team.example.com:8443"),
        (
            "https://bücher.example.com",
            "https://xn--bcher-kva.example.com",
        ),  # an international name, as ASCII
        ("https://a-b.c-d.example.org", "https://a-b.c-d.example.org"),
    ],
)
def test_a_usable_address_is_given_as_a_browser_names_its_origin(typed: str, address: str) -> None:
    assert site_address(typed) == address


@pytest.mark.parametrize(
    ("typed", "code"),
    [
        ("http://team.example.com", "site.not_https"),
        ("team.example.com", "site.not_https"),
        ("ftp://team.example.com", "site.not_https"),
        ("https://team.example.com/dashboard", "site.has_path"),
        ("https://team.example.com/?x=1", "site.has_path"),
        ("https://team.example.com?", "site.has_path"),
        ("https://team.example.com#top", "site.has_path"),
        ("https://user@team.example.com", "site.has_user"),
        ("https://user:pass@team.example.com", "site.has_user"),
        ("https://1.2.3.4", "site.ip_address"),
        ("https://[::1]", "site.ip_address"),
        ("https://localhost", "site.local_name"),
        ("https://localhost:8765", "site.local_name"),
        ("https://team.localhost", "site.local_name"),
        ("https://box.local", "site.local_name"),
        ("https://team", "site.bad_host"),  # one label: not a real name
        ("https://team.example.com.", "site.bad_host"),
        ("https://-team.example.com", "site.bad_host"),
        ("https://te_am.example.com", "site.bad_host"),
        ("https://team.example.123", "site.bad_host"),
        ("https://team example.com", "site.bad_host"),
        ("https://team.example.com\\@evil.example.net", "site.bad_host"),
        ("https://", "site.bad_host"),
        ("https://team.example.com:0", "site.bad_port"),
        ("https://team.example.com:65536", "site.bad_port"),
        ("https://team.example.com:", "site.bad_port"),
        ("https://team.example.com:84a3", "site.bad_port"),
        ("https://" + "a" * 300 + ".com", "site.too_long"),
    ],
)
def test_a_malformed_address_is_refused_with_its_reason(typed: str, code: str) -> None:
    with pytest.raises(SiteAddressError) as caught:
        site_address(typed)
    assert caught.value.code == code


def test_every_refusal_is_a_verdict_the_page_can_explain() -> None:
    assert {SiteVerdict(code).value for code in PROBLEMS} == PROBLEMS


def test_a_site_address_is_a_passkey_site_named_by_its_host() -> None:
    site = site_of("https://Team.Example.com:8443/")
    assert site == Site(rp_id="team.example.com", origin="https://team.example.com:8443")
    assert not is_local(site)
    assert is_local(LOCAL)
    assert LOCAL.rp_id == LOCAL_RP_ID


@pytest.mark.parametrize(
    "host", ["localhost:8765", "localhost", "127.0.0.1:8765", "127.0.0.1", "LOCALHOST:8765"]
)
def test_local_names_are_always_this_computers_own_site(host: str) -> None:
    sites = Sites(LOCAL, site_of("https://team.example.com"))
    assert sites.for_host(host) is LOCAL


@pytest.mark.parametrize("host", ["team.example.com", "Team.Example.com", "team.example.com:443"])
def test_the_site_address_host_is_its_site(host: str) -> None:
    remote = site_of("https://team.example.com")
    assert Sites(LOCAL, remote).for_host(host) is remote


@pytest.mark.parametrize(
    "host",
    [
        "",
        "evil.example.net",
        "team.example.com.evil.example.net",  # never a substring: the whole host name
        "evilteam.example.com",
        "xteam.example.com",
        "team.example.com:8443",  # another port is another origin
        "team.example.com@evil.example.net",
        "[::1]:8765",
        "team.example.com:abc",
    ],
)
def test_any_other_host_is_refused(host: str) -> None:
    assert Sites(LOCAL, site_of("https://team.example.com")).for_host(host) is None


def test_a_site_with_its_own_port_answers_that_port() -> None:
    remote = site_of("https://team.example.com:8443")
    sites = Sites(LOCAL, remote)
    assert sites.for_host("team.example.com:8443") is remote
    assert sites.for_host("team.example.com:443") is None


def test_with_no_site_address_only_localhost_is_answered() -> None:
    sites = Sites(LOCAL)
    assert sites.for_host("team.example.com") is None
    sites.set_remote("https://team.example.com")
    assert sites.remote is not None
    assert sites.for_host("team.example.com") is sites.remote
    sites.set_remote(None)
    assert sites.remote is None
    assert sites.for_host("team.example.com") is None


def test_setting_an_unusable_address_is_refused() -> None:
    sites = Sites(LOCAL)
    with pytest.raises(SiteAddressError):
        sites.set_remote("http://team.example.com")
    assert sites.remote is None


def test_the_current_site_is_known_only_inside_a_request() -> None:
    remote = site_of("https://team.example.com")
    assert current_site() is None
    with through(remote):
        assert current_site() is remote
        with through(LOCAL):
            assert current_site() is LOCAL
        assert current_site() is remote
    assert current_site() is None
