"""The Healthchecks connector: one GET, only slug, status and last ping kept (F11 slice 5a)."""

from __future__ import annotations

import asyncio
import pathlib
from datetime import UTC, datetime

import pytest
import yaml

from agentzaaheen.core.sdk import (
    CheckStatus,
    HeartbeatCheck,
    HeartbeatReport,
    SharedItem,
    SourceError,
    SourceErrorCode,
)
from agentzaaheen.plugins.connectors.healthchecks import (
    CHECKS_PATH,
    FakeHealthchecksApi,
    HealthchecksSource,
)
from agentzaaheen.plugins.connectors.healthchecks.connect import CONNECTABLE

NOW = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)


def fetch(
    answer: dict[str, object] | SourceErrorCode,
) -> tuple[tuple[HeartbeatCheck, ...], FakeHealthchecksApi]:
    api = FakeHealthchecksApi(answer)
    report = asyncio.run(HealthchecksSource(api).fetch(now=NOW))
    assert report.fetched_at == NOW
    return report.checks, api


def test_each_check_keeps_only_its_slug_status_and_last_ping() -> None:
    checks, api = fetch(
        {
            "checks": [
                {
                    "slug": "zaaheen",
                    "name": "Zaaheen (outside checker)",
                    "desc": "free text never read",
                    "status": "down",
                    "last_ping": "2026-10-27T08:02:27+00:00",
                    "unique_key": "abc",
                },
                {"slug": "eva", "status": "new", "last_ping": None},
            ]
        }
    )
    assert checks == (
        HeartbeatCheck(
            slug="zaaheen", status=CheckStatus.DOWN, last_ping=datetime(2026, 10, 27, 8, 2, 27, tzinfo=UTC)
        ),
        HeartbeatCheck(slug="eva", status=CheckStatus.NEW, last_ping=None),
    )
    assert api.asked == [(CHECKS_PATH, {})]


@pytest.mark.parametrize(
    "item",
    [
        {"slug": "", "status": "up"},  # a check with no slug
        {"slug": "Not A Slug", "status": "up"},
        {"slug": "x" * 65, "status": "up"},
        {"slug": "zaaheen", "status": "started-and-something-new"},  # a status this code does not know
        {"status": "up"},
        "not an object",
    ],
)
def test_a_check_we_cannot_judge_is_left_out_so_monitoring_calls_it_missing(item: object) -> None:
    checks, _ = fetch({"checks": [item, {"slug": "eva", "status": "up"}]})
    assert [c.slug for c in checks] == ["eva"]


@pytest.mark.parametrize("when", ["2026-10-27T08:02:27", "yesterday", 12345])
def test_a_ping_time_without_a_zone_or_not_a_time_is_dropped(when: object) -> None:
    checks, _ = fetch({"checks": [{"slug": "eva", "status": "up", "last_ping": when}]})
    assert checks[0].last_ping is None


def test_an_answer_without_a_list_of_checks_is_a_bad_response() -> None:
    with pytest.raises(SourceError) as caught:
        fetch({"checks": "nope"})
    assert caught.value.code is SourceErrorCode.BAD_RESPONSE


def test_more_checks_than_one_project_should_have_is_refused() -> None:
    with pytest.raises(SourceError) as caught:
        fetch({"checks": [{"slug": f"c{i}", "status": "up"} for i in range(201)]})
    assert caught.value.code is SourceErrorCode.TOO_MUCH_DATA


def test_a_refused_key_travels_as_its_code() -> None:
    with pytest.raises(SourceError) as caught:
        fetch(SourceErrorCode.AUTH)
    assert caught.value.code is SourceErrorCode.AUTH


def test_the_manifest_names_the_one_host_and_endpoint_read_only() -> None:
    import agentzaaheen.plugins.connectors.healthchecks as plugin  # noqa: PLC0415  # the folder it lives in

    manifest = yaml.safe_load(
        pathlib.Path(plugin.__file__).with_name("plugin.yaml").read_text(encoding="utf-8")
    )
    assert manifest["permissions"] == ["read"]
    assert manifest["egress"] == ["healthchecks.io"]
    assert manifest["endpoints"] == [f"GET {CHECKS_PATH}"]


KEY_A = "a" * 40
KEY_B = "b" * 40
SHARED: dict[str, object] = {
    "checks": [
        {
            "slug": "acme-backup",
            "name": "Acme backup",
            "tags": "acme nightly",
            "status": "up",
            "unique_key": KEY_A,
            "desc": "free text never read",
        },
        {"slug": "other-site", "name": "Other\tsite\n", "tags": "", "status": "down", "unique_key": KEY_B},
        {"slug": "no-key", "status": "up"},  # a read-write key's answer: no unique_key, so never matched
        {"name": "No slug", "status": "paused", "unique_key": "c" * 40},
        {"slug": "odd-status", "status": "brand-new", "unique_key": "d" * 40},
        {"slug": "bad-key", "status": "up", "unique_key": "not a key!"},
    ]
}


def test_a_tag_is_filtered_here_and_never_asked_of_healthchecks() -> None:
    api = FakeHealthchecksApi(SHARED)
    report = asyncio.run(HealthchecksSource(api, tag="ACME").fetch(now=NOW))
    assert [check.slug for check in report.checks] == ["acme-backup"]
    assert api.asked == [(CHECKS_PATH, {})]


def test_a_shared_read_keeps_each_checks_key_names_and_tags_in_memory() -> None:
    api = FakeHealthchecksApi(SHARED)
    read = asyncio.run(CONNECTABLE.shared_read(api, {"tag": "ignored"}, NOW))  # type: ignore[arg-type]
    assert api.asked == [(CHECKS_PATH, {})]
    assert read.items == (
        SharedItem(key=KEY_A, slug="acme-backup", name="Acme backup", tags=("acme", "nightly"), status="up"),
        SharedItem(key=KEY_B, slug="other-site", name="Other site", tags=(), status="down"),
        SharedItem(key="c" * 40, slug=None, name="No slug", tags=(), status="paused"),
        SharedItem(key="d" * 40, slug="odd-status", name=None, tags=(), status="unknown"),
    )
    kept, empty = read.keep(frozenset({KEY_A})), read.keep(frozenset())
    assert isinstance(kept, HeartbeatReport)
    assert isinstance(empty, HeartbeatReport)
    assert [c.slug for c in kept.checks] == ["acme-backup"]
    assert empty.checks == ()
    assert empty.fetched_at == NOW


def test_odd_names_and_tags_are_cleaned_or_dropped() -> None:
    long: dict[str, object] = {
        "slug": "x",
        "name": "n" * 300,
        "tags": " ".join(f"t{i}" for i in range(30)),
        "status": "up",
    }
    blank: dict[str, object] = {"slug": "y", "name": "\x00\x01", "tags": 7, "status": "up"}
    api = FakeHealthchecksApi({"checks": [long | {"unique_key": KEY_A}, blank | {"unique_key": KEY_B}]})
    items = asyncio.run(HealthchecksSource(api).shared(now=NOW)).items
    assert items[0].name == "n" * 200
    assert len(items[0].tags) == 20
    assert items[1].name is None
    assert items[1].tags == ()


def test_the_connection_tag_is_its_own_or_none() -> None:
    assert CONNECTABLE.tag_of({"tag": "mine"}) == "mine"
    assert CONNECTABLE.tag_of({"tag": ""}) is None
    assert CONNECTABLE.tag_of({}) is None
