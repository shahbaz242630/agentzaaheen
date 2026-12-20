"""Shared accounts: one outside account holding items for several projects (SDK 1.19.0).

One Healthchecks project often holds the checks of every product the owner
runs, read with one read-only key. Each project (workspace) must see only its
own checks, worked out from each workspace's **own** data, for every workspace,
old or new, with nothing typed by hand. This module is that rule, pure and the
same everywhere:

- a :class:`SharedItem` is one item of the account as read (its key, short
  name, name, tags and status). It lives in memory only: never stored, never
  logged at info level;
- an :class:`OwnerMark` is one workspace as the rule sees it: its slug, its
  display name and its tag (the connection's ``tag`` setting, else the slug);
- :class:`Owners` is every active workspace's mark, plus the owner's own
  assignments (item key to workspace slug, saved in the app);
- :func:`owner_of` says which workspace an item belongs to, or ``None``.

The rule, in order:

1. **Assigned in the app**: the owner said "this check belongs to project X".
2. **Tag**: the item carries exactly one workspace's tag.
3. **Name**: the item carries no workspace's tag, and its short name or name
   matches exactly one workspace's slug or display name (case does not
   matter; a short name matches when it is the slug or starts with
   ``<slug>-`` / ``<slug>_``; a name matches a whole word or phrase).

Anything that matches two workspaces (two tags, or two names) belongs to no
workspace: it is never guessed. The owner then assigns it.

A connector whose one account serves several workspaces implements
:class:`SharedSource`: :meth:`SharedSource.shared_read` reads every item once
and hands back a :class:`SharedRead` (the items, and how to make the batch of
only some of them); the core works out each workspace's items with
:func:`owner_of` and lists the ones that belong to nobody for the owner.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.sdk.backend import JsonReader
from agentzaaheen.core.sdk.connect import ConnectorBatch, ConnectSettings

MAX_ITEM_KEY = 64
MAX_ITEM_NAME = 200
MAX_TAGS = 20
MAX_SHARED_ITEMS = 500
ITEM_KEY = r"^[A-Za-z0-9_-]{1,64}$"
_SLUG_JOINS = ("-", "_")


class SharedItem(BaseModel):
    """One item of a shared account, as read: in memory only (never stored, never logged at info level).

    ``key`` is the account's own stable id for it (Healthchecks: ``unique_key``); ``slug`` its short name;
    ``name`` the name the owner gave it; ``tags`` its tags; ``status`` the vendor's word for how it stands.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(pattern=ITEM_KEY)
    slug: str | None = Field(default=None, max_length=MAX_ITEM_NAME)
    name: str | None = Field(default=None, max_length=MAX_ITEM_NAME)
    tags: tuple[str, ...] = Field(default=(), max_length=MAX_TAGS)
    status: str = Field(default="unknown", pattern=r"^[a-z_]{1,20}$")


class OwnerMark(BaseModel):
    """One workspace as the rule sees it: its slug, display name and tag (``None``: its slug is its tag)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=MAX_ITEM_NAME)
    tag: str | None = Field(default=None, min_length=1, max_length=50)

    @property
    def own_tag(self) -> str:
        """The tag that marks this workspace's items: the one set on its connection, else its slug."""
        return self.tag or self.slug


@dataclass(frozen=True)
class Owners:
    """Every active workspace's mark, and the owner's assignments (item key to workspace slug)."""

    marks: tuple[OwnerMark, ...]
    assigned: Mapping[str, str]


def _words(text: str) -> str:
    """``text`` folded for matching: lower case, every run of non-letters and non-digits one space."""
    return " ".join(re.split(r"[^0-9a-z]+", text.casefold())).strip()


def _has_phrase(text: str, phrase: str) -> bool:
    """Whether ``phrase`` is in ``text`` as whole words (both folded first)."""
    want = _words(phrase)
    return bool(want) and f" {want} " in f" {_words(text)} "


def _slug_matches(item_slug: str, slug: str) -> bool:
    """The item's short name is the workspace's slug, or starts with it and a ``-`` or ``_``."""
    have, want = item_slug.casefold(), slug.casefold()
    return have == want or any(have.startswith(want + join) for join in _SLUG_JOINS)


def name_matches(item: SharedItem, mark: OwnerMark) -> bool:
    """Whether the item's short name or name points at this workspace (rule 3, before ambiguity)."""
    if item.slug and _slug_matches(item.slug, mark.slug):
        return True
    if item.name:
        return _has_phrase(item.name, mark.name) or _has_phrase(item.name, mark.slug)
    return False


def _tag_owners(item: SharedItem, marks: Sequence[OwnerMark]) -> list[OwnerMark]:
    tags = {tag.casefold() for tag in item.tags}
    return [mark for mark in marks if mark.own_tag.casefold() in tags]


def owner_of(item: SharedItem, owners: Owners) -> str | None:
    """The slug of the workspace ``item`` belongs to, or ``None`` (no match, or more than one).

    An assignment wins, then a tag, then a name. An assignment to a workspace that is not active is
    ignored (the item is matched as if it had none).
    """
    slugs = {mark.slug for mark in owners.marks}
    assigned = owners.assigned.get(item.key)
    if assigned is not None and assigned in slugs:
        return assigned
    tagged = _tag_owners(item, owners.marks)
    if tagged:  # one workspace's tag: that workspace; two: ambiguous, never guessed
        return tagged[0].slug if len(tagged) == 1 else None
    named = [mark for mark in owners.marks if name_matches(item, mark)]
    return named[0].slug if len(named) == 1 else None


def owned_by(items: Sequence[SharedItem], owners: Owners, slug: str) -> frozenset[str]:
    """The keys of the items that belong to the workspace ``slug``."""
    return frozenset(item.key for item in items if owner_of(item, owners) == slug)


def unowned(items: Sequence[SharedItem], owners: Owners) -> tuple[SharedItem, ...]:
    """The items that belong to no workspace, each once (by key), in the order read."""
    seen: set[str] = set()
    out: list[SharedItem] = []
    for item in items:
        if item.key in seen:
            continue
        seen.add(item.key)
        if owner_of(item, owners) is None:
            out.append(item)
    return tuple(out)


@dataclass(frozen=True)
class SharedRead:
    """One read of a shared account: every item, and the batch made of only the items with the keys given."""

    items: tuple[SharedItem, ...]
    keep: Callable[[frozenset[str]], ConnectorBatch]


@runtime_checkable
class SharedSource(Protocol):
    """A connectable whose one account serves several workspaces (Healthchecks). Optional.

    The core then reads it through :meth:`shared_read` instead of ``reader`` and shows each workspace
    only the items :func:`owner_of` gives it.
    """

    def tag_of(self, settings: ConnectSettings) -> str | None:
        """The tag a connection's settings set for its workspace (``None``: its slug is its tag)."""
        ...

    async def shared_read(self, http: JsonReader, settings: ConnectSettings, now: datetime) -> SharedRead:
        """Every item of the account, read once. Raises ``SourceError`` (or a subclass) only."""
        ...
