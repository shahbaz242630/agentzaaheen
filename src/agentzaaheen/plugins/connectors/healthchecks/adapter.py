"""The real Healthchecks source: one read-only GET of every check, mapped to ``HeartbeatReport``.

Every check of the project is read (no ``?tag=``: a check nobody tagged is never silently lost). One
Healthchecks project often holds the checks of several products, so the core works out which checks
belong to which workspace (``core.sdk.shared``: an assignment, then a tag, then a name) and shows each
workspace only its own; the checks that belong to none are listed for the owner. For that, each check's
``unique_key``, ``name`` and ``tags`` are read **in memory only**: never stored, never logged.

Only each check's slug, status and last ping reach the card. A check with no slug this code can use, or a
status it does not know, is not listed but counted: as down when Healthchecks says it is down, else as not
read. So nothing is ever counted as fine that was not read as fine, and the Monitoring agent says that the
check it expected is missing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError

from agentzaaheen.core.sdk import (
    CheckStatus,
    HeartbeatCheck,
    HeartbeatReport,
    JsonGetter,
    SharedItem,
    SharedRead,
    SourceError,
    SourceErrorCode,
)

SOURCE = "healthchecks"
BASE_URL = "https://healthchecks.io"
ALLOWED_HOSTS = frozenset({"healthchecks.io"})
API_HEADERS = {"Accept": "application/json"}
CHECKS_PATH = "/api/v3/checks/"
KEY_HEADER = "X-Api-Key"
MAX_CHECKS = 200  # the SDK's limit for one report
MAX_NAME = 200  # a longer name is cut (it is only matched and shown to the owner)
_STATUSES = {status.value: status for status in CheckStatus}


@dataclass(frozen=True)
class ReadCheck:
    """One check as read: its card line and its matching item (either may be ``None``), and its status."""

    card: HeartbeatCheck | None
    item: SharedItem | None
    status: CheckStatus | None = None


class HealthchecksSource:
    """Every check of one Healthchecks project, read with its read-only key.

    ``tag``: only the checks that carry it are kept (filtered here, never asked of Healthchecks), for a
    caller that reads one connection on its own; the core reads shared accounts with :meth:`read_all`.
    """

    def __init__(self, http: JsonGetter, *, tag: str | None = None) -> None:
        self._http = http
        self._tag = tag

    @property
    def source(self) -> str:
        """The connector id."""
        return SOURCE

    async def read_all(self) -> tuple[ReadCheck, ...]:
        """Every check of the project, once."""
        body = await self._http.get_json(CHECKS_PATH, {})
        raw = body.get("checks")
        if not isinstance(raw, list):
            raise SourceError(SourceErrorCode.BAD_RESPONSE, "the answer has no list of checks")
        if len(raw) > MAX_CHECKS:
            raise SourceError(SourceErrorCode.TOO_MUCH_DATA, "more checks than one project should have")
        return tuple(_read(item) if isinstance(item, dict) else ReadCheck(None, None) for item in raw)

    async def fetch(self, *, now: datetime) -> HeartbeatReport:
        """Every check (only those with the tag, if one was given), as of ``now``."""
        read = await self.read_all()
        if self._tag is not None:
            want = self._tag.casefold()
            tagged = [r for r in read if r.item and want in {t.casefold() for t in r.item.tags}]
            # One whose tags cannot be read could carry it: counted as not read.
            read = (*tagged, *(ReadCheck(None, None) for r in read if r.item is None))
        return report(read, None, now)

    async def shared(self, *, now: datetime) -> SharedRead:
        """Every check, read once: each one's key, names and tags, and the card of only the checks kept."""
        read = await self.read_all()
        items = tuple(r.item for r in read if r.item is not None)
        return SharedRead(items=items, keep=lambda keys: report(read, keys, now))


def report(read: Sequence[ReadCheck], keys: frozenset[str] | None, now: datetime) -> HeartbeatReport:
    """The card's report: every check read (``keys`` None), or only the checks with those keys.

    A check with no key of its own could be anyone's: with ``keys``, each workspace hears that one could not
    be read, whatever its status, and none is told that it is its own.
    """
    checks: list[HeartbeatCheck] = []
    down = unread = 0
    for one in read:
        if keys is not None and one.item is None:
            unread += 1
        elif keys is not None and one.item is not None and one.item.key not in keys:
            continue
        elif one.card is not None:
            checks.append(one.card)
        elif one.status is CheckStatus.DOWN:
            down += 1
        else:
            unread += 1
    return HeartbeatReport(checks=tuple(checks), down_unnamed=down, unread=unread, fetched_at=now)


def _read(item: dict[str, object]) -> ReadCheck:
    status = _STATUSES.get(str(item.get("status")))
    return ReadCheck(card=_card(item, status), item=_item(item, status), status=status)


def _card(item: dict[str, object], status: CheckStatus | None) -> HeartbeatCheck | None:
    if status is None:
        return None
    try:
        return HeartbeatCheck(slug=item.get("slug"), status=status, last_ping=_when(item.get("last_ping")))
    except ValidationError:  # no slug, or not one of our short names
        return None


def _item(item: dict[str, object], status: CheckStatus | None) -> SharedItem | None:
    """The check for matching: its key, short name, name and tags; ``None`` without a usable key."""
    key = item.get("unique_key")
    if not isinstance(key, str):
        return None
    try:
        return SharedItem(
            key=key,
            slug=_text(item.get("slug")),
            name=_text(item.get("name")),
            tags=_tags(item.get("tags")),
            status=status.value if status is not None else "unknown",
        )
    except ValidationError:  # a key that is not one
        return None


def _text(value: object) -> str | None:
    """A short name or name: one line, no control characters, at most ``MAX_NAME`` characters."""
    if not isinstance(value, str):
        return None
    clean = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    return clean[:MAX_NAME] or None


def _tags(value: object) -> tuple[str, ...]:
    """Healthchecks' tags: one space-separated string (the first 20 kept)."""
    if not isinstance(value, str):
        return ()
    return tuple(tag[:50] for tag in value.split())[:20]


def _when(value: object) -> datetime | None:
    """A ping time with its zone, else ``None`` (never pinged, or not a time we can trust)."""
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo is not None else None
