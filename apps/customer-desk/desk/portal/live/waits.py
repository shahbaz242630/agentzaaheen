"""What waits for the owner, counted once for every place that says a number.

The parts never overlap: an email whose reply is ready counts as that reply, on the Proposals tab, and no more
as an email that waits. So a project's head, its tabs, Home, the summary and the chat add up to the same.
"""

from __future__ import annotations

from dataclasses import dataclass

from desk.chat_facts import Known, gather
from desk.portal.live import chains, mail
from desk.portal.live.answers import many
from desk.store import Tx


@dataclass(frozen=True)
class Waits:
    """How many of each kind wait for the owner now."""

    emails: int  # left to a person, without a reply; the Email tab
    severe: int  # of these
    replies: int
    fixes: int
    posts: int
    results: int  # of a chain, or of an agent at its own time
    lessons: int

    @property
    def on_proposals(self) -> int:
        """All that waits on the Proposals tab: the number on the tab."""
        return self.replies + self.fixes + self.posts + self.results + self.lessons

    @property
    def total(self) -> int:
        """Everything that waits: the number in the project's head."""
        return self.emails + self.on_proposals

    def words(self) -> str:
        """The same in one sentence for the chat, which must not add anything up itself."""
        if not self.total:
            return "Waiting for the owner now: 0 in all. Nothing waits."
        parts = [
            many(count, one, more)
            for count, one, more in (
                (self.emails, "email left to you", "emails left to you"),
                (self.replies, "reply", "replies"),
                (self.fixes, "website fix", "website fixes"),
                (self.posts, "post", "posts"),
                (self.results, "result to decide", "results to decide"),
                (self.lessons, "lesson", "lessons"),
            )
            if count
        ]
        return (
            f"Waiting for the owner now: {self.total} in all: {', '.join(parts)}. On the Proposals tab: "
            f"{self.on_proposals}. On the Email tab: {self.emails}, {self.severe} of them severe."
        )


def waits(tx: Tx, desk_id: str) -> Waits:
    """Count it now."""

    def open_(kind: str) -> int:
        return tx.number(
            "SELECT COUNT(*) FROM proposals WHERE desk_id = ? AND kind = ? AND state = 'open'", desk_id, kind
        )

    emails = mail.waiting(tx, desk_id)
    return Waits(
        emails["waiting"], emails["severe"], open_("reply"), open_("site_change"), open_("post"),
        chains.undecided(tx, desk_id),
        tx.number("SELECT COUNT(*) FROM lessons WHERE desk_id = ? AND state = 'proposed'", desk_id),
    )  # fmt: skip


def known(tx: Tx, desk_id: str, question: str) -> list[Known]:
    """The desk's facts for a chat or an agent, with what waits counted as the pages count it."""
    said = Known("waiting", waits(tx, desk_id).words(), "What waits for you", "report")
    return [said if one.id == said.id else one for one in gather(tx, desk_id, question).known]
