"""The shared-account rule: which workspace each item of one account belongs to (SDK 1.19.0).

Every workspace here is made up: the rule is built from each workspace's own slug, name and tag, so it
works for any tenant, old or new.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from agentzaaheen.core.sdk import (
    HeartbeatReport,
    OwnerMark,
    Owners,
    SharedItem,
    SharedRead,
    SharedSource,
    owned_by,
    owner_of,
    unowned,
)
from agentzaaheen.core.sdk.shared import name_matches

ACME = OwnerMark(slug="acme", name="Acme Tools")
LAMP = OwnerMark(slug="bright-lamp", name="Bright Lamp")
CUSTOM = OwnerMark(slug="quill", name="Quill", tag="writer")
MARKS = (ACME, LAMP, CUSTOM)
NONE: dict[str, str] = {}


def item(
    key: str = "k1", *, slug: str | None = None, name: str | None = None, tags: tuple[str, ...] = ()
) -> SharedItem:
    return SharedItem(key=key, slug=slug, name=name, tags=tags, status="up")


def owner(
    one: SharedItem, assigned: dict[str, str] = NONE, marks: tuple[OwnerMark, ...] = MARKS
) -> str | None:
    return owner_of(one, Owners(marks=marks, assigned=assigned))


# --- 1. assigned in the app wins ----------------------------------------------------------------------


def test_an_assignment_wins_over_a_tag_and_a_name() -> None:
    tagged = item(slug="acme-backup", tags=("acme",))
    assert owner(tagged) == "acme"
    assert owner(tagged, {"k1": "bright-lamp"}) == "bright-lamp"


def test_an_assignment_to_a_workspace_that_is_not_active_is_ignored() -> None:
    assert owner(item(slug="acme-backup"), {"k1": "gone"}) == "acme"
    assert owner(item(slug="nothing"), {"k1": "gone"}) is None


def test_an_assignment_names_an_item_that_matches_twice() -> None:
    twice = item(tags=("acme", "bright-lamp"))
    assert owner(twice) is None
    assert owner(twice, {"k1": "acme"}) == "acme"


# --- 2. the tag: the connection's own, else the slug ---------------------------------------------------


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        (("acme",), "acme"),
        (("ACME", "nightly"), "acme"),  # case does not matter
        (("bright-lamp",), "bright-lamp"),
        (("writer",), "quill"),  # the tag the connection set
        (("quill",), None),  # its slug is not its tag once it set its own (and the name is not a match)
        (("acme", "writer"), None),  # two workspaces' tags: never guessed
        (("nightly",), None),
    ],
)
def test_a_tag_marks_its_workspace(tags: tuple[str, ...], expected: str | None) -> None:
    assert owner(item(tags=tags)) == expected


def test_a_tag_wins_over_a_name_that_points_elsewhere() -> None:
    assert owner(item(slug="acme-backup", tags=("bright-lamp",))) == "bright-lamp"


def test_a_workspace_with_a_tag_of_its_own_uses_it() -> None:
    assert CUSTOM.own_tag == "writer"
    assert ACME.own_tag == "acme"


# --- 3. the name, only when no workspace's tag is carried ---------------------------------------------


@pytest.mark.parametrize(
    ("slug", "name", "expected"),
    [
        ("acme", None, "acme"),
        ("acme-backup", None, "acme"),
        ("acme_backup", None, "acme"),
        ("ACME-Backup", None, "acme"),
        ("acmeish", None, None),  # starts with the slug but not as a whole part
        ("bright-lamp-site", None, "bright-lamp"),
        (None, "Bright Lamp nightly backup", "bright-lamp"),  # the display name as a phrase
        (None, "acme: site up", "acme"),  # the slug as a whole word
        (None, "Acme Tools (outside checker)", "acme"),
        (None, "Acmeish thing", None),
        (None, "bright-lamp backup", "bright-lamp"),
        (None, None, None),
        ("unrelated", "Unrelated", None),
    ],
)
def test_a_name_or_short_name_points_at_its_workspace(
    slug: str | None, name: str | None, expected: str | None
) -> None:
    assert owner(item(slug=slug, name=name)) == expected


def test_a_name_that_matches_two_workspaces_belongs_to_none() -> None:
    assert owner(item(name="Acme and Bright Lamp together")) is None
    nested = (OwnerMark(slug="shop", name="Shop"), OwnerMark(slug="shop-pro", name="Shop Pro"))
    assert owner(item(slug="shop-pro-backup"), marks=nested) is None  # both match: the owner decides
    assert owner(item(slug="shop-backup"), marks=nested) == "shop"


def test_an_unrelated_tag_does_not_stop_the_name_match() -> None:
    assert owner(item(slug="acme-backup", tags=("nightly",))) == "acme"


def test_name_matches_needs_something_to_match() -> None:
    assert not name_matches(item(), ACME)


# --- the helpers ---------------------------------------------------------------------------------------


def test_owned_by_and_unowned_split_the_items() -> None:
    items = (
        item("k1", slug="acme-backup"),
        item("k2", tags=("writer",)),
        item("k3", name="Mystery job"),
        item("k3", name="Mystery job"),  # read twice (two connections): listed once
        item("k4", tags=("acme", "writer")),
    )
    owners = Owners(marks=MARKS, assigned={})
    assert owned_by(items, owners, "acme") == frozenset({"k1"})
    assert owned_by(items, owners, "quill") == frozenset({"k2"})
    assert owned_by(items, owners, "bright-lamp") == frozenset()
    assert [i.key for i in unowned(items, owners)] == ["k3", "k4"]


def test_no_workspaces_means_nothing_is_owned() -> None:
    assert owner(item(slug="acme-backup", tags=("acme",)), marks=()) is None


@pytest.mark.parametrize(
    "bad",
    [
        {"key": "has space"},
        {"key": ""},
        {"key": "k" * 65},
        {"key": "k", "status": "Up!"},
        {"key": "k", "tags": tuple(f"t{i}" for i in range(21))},
    ],
)
def test_an_item_that_is_not_one_is_refused(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SharedItem.model_validate(bad)


def test_a_shared_read_carries_its_items_and_how_to_keep_some() -> None:
    now = datetime(2026, 12, 20, tzinfo=UTC)
    read = SharedRead(items=(item(),), keep=lambda keys: HeartbeatReport(checks=(), fetched_at=now))
    kept = read.keep(frozenset())
    assert isinstance(kept, HeartbeatReport)
    assert kept.fetched_at == now


def test_shared_source_is_a_runtime_protocol() -> None:
    class Plain:
        pass

    assert not isinstance(Plain(), SharedSource)


# --- properties ----------------------------------------------------------------------------------------

_SLUGS = st.from_regex(r"[a-z]{3,8}(-[a-z]{3,8})?", fullmatch=True)
_TAGS = st.lists(st.from_regex(r"[a-z-]{1,10}", fullmatch=True), max_size=4).map(tuple)


@st.composite
def _world(draw: st.DrawFn) -> tuple[tuple[OwnerMark, ...], SharedItem, dict[str, str]]:
    slugs = draw(st.lists(_SLUGS, min_size=1, max_size=4, unique=True))
    marks = tuple(OwnerMark(slug=slug, name=slug.replace("-", " ").title()) for slug in slugs)
    one = SharedItem(
        key="k",
        slug=draw(st.one_of(st.none(), st.sampled_from(slugs).map(lambda s: s + "-job"), _SLUGS)),
        name=draw(st.one_of(st.none(), st.text(max_size=40))),
        tags=draw(_TAGS),
    )
    assigned = draw(st.one_of(st.just({}), st.sampled_from(slugs).map(lambda s: {"k": s})))
    return marks, one, assigned


@given(_world())
def test_an_item_belongs_to_at_most_one_workspace_and_only_to_one_that_exists(
    world: tuple[tuple[OwnerMark, ...], SharedItem, dict[str, str]],
) -> None:
    marks, one, assigned = world
    owners = Owners(marks=marks, assigned=assigned)
    found = owner_of(one, owners)
    assert found is None or found in {m.slug for m in marks}
    if assigned:
        assert found == assigned["k"]
    claimed = [m.slug for m in marks if owned_by((one,), owners, m.slug)]
    assert len(claimed) <= 1
    assert (unowned((one,), owners) == ()) == (found is not None)


@given(_world())
def test_the_answer_does_not_depend_on_the_order_of_the_workspaces(
    world: tuple[tuple[OwnerMark, ...], SharedItem, dict[str, str]],
) -> None:
    marks, one, assigned = world
    forward = owner_of(one, Owners(marks=marks, assigned=assigned))
    backward = owner_of(one, Owners(marks=tuple(reversed(marks)), assigned=assigned))
    assert forward == backward


@given(_SLUGS, _SLUGS)
def test_a_slug_tag_always_finds_its_workspace(mine: str, other: str) -> None:
    marks = (OwnerMark(slug=mine, name="One"),) + (
        () if other == mine else (OwnerMark(slug=other, name="Two"),)
    )
    assert owner_of(item(tags=(mine.upper(),)), Owners(marks=marks, assigned={})) == mine
