"""What the dashboard is sent: projects, their cards, and the chat's model list.

These shapes are the contract between the API and the web UI (the UI checks
every response against the same shapes with zod). Money travels as integer
minor units with its currency, times as UTC; the UI formats both.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentzaaheen.core.metrics import Freshness

_SLUG = r"^[a-z0-9][a-z0-9-]{0,39}$"
_CODE = r"^[a-z0-9_]+(\.[a-z0-9_]+)*$"
CHAT_QUOTE_CHARS = 8_000  # a chat card's word-for-word text at most: an email reply draft's own limit


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Money(_View):
    """An amount in integer minor units (cents, pence) of one currency."""

    kind: Literal["money"] = "money"
    minor: int
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class Count(_View):
    """How many of something."""

    kind: Literal["count"] = "count"
    value: int = Field(ge=0)


class Percent(_View):
    """A percentage in basis points (99.95% is 9995), so no floats travel."""

    kind: Literal["percent"] = "percent"
    basis_points: int = Field(ge=0, le=10_000)


class NotKnown(_View):
    """A number we cannot give truthfully; shown as "unknown", never as 0."""

    kind: Literal["unknown"] = "unknown"
    reason: str = Field(pattern=_CODE)


Value = Annotated[Money | Count | Percent | NotKnown, Field(discriminator="kind")]


class Metric(_View):
    """One labelled number on a card."""

    label: str = Field(min_length=1, max_length=40)
    value: Value
    detail: str | None = Field(default=None, max_length=80)


class Tone(StrEnum):
    """How an entry should look: fine, neutral, needs a look, or urgent."""

    OK = "ok"
    INFO = "info"
    WARN = "warn"
    ALERT = "alert"


class Entry(_View):
    """One line in a card's list, e.g. an escalation or something an agent did.

    ``colours``: whether the line may turn its project's colour. Not for one that needs a look and is part
    of any ordinary week (a failed payment): a project that is always amber is one nobody looks at. Such a
    line is no open alert either. It is sent only when it is false.
    """

    text: str = Field(min_length=1, max_length=160)
    tone: Tone = Tone.INFO
    at: datetime | None = None
    colours: bool = Field(default=True, exclude_if=bool)


class Card(_View):
    """One source's view of a project: numbers plus a short list of lines.

    A card whose data is not fresh may only carry unknown numbers (PRD F1.7),
    so a stale card can never show an old figure as if it were current.
    """

    id: str = Field(pattern=_SLUG)
    title: str = Field(min_length=1, max_length=40)
    source: str = Field(min_length=1, max_length=40)
    freshness: Freshness
    last_success_at: datetime | None = None
    sample: bool
    # False only for a service offered but never connected (F21): not a failed read, so the daily
    # summary and the briefing leave it out instead of saying it "could not be read".
    connected: bool = True
    metrics: tuple[Metric, ...] = ()
    entries: tuple[Entry, ...] = ()
    # What is wrong with the service itself, by its own word, though it was read well: its numbers never say
    # it (a paused backend still counts yesterday's requests). For the agents' facts, never sent to the page.
    trouble: Literal["paused", "unwell", "unsettled"] | None = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def _stale_means_unknown(self) -> Card:
        if not self.freshness.usable and any(not isinstance(m.value, NotKnown) for m in self.metrics):
            raise ValueError(f"card {self.id!r} is {self.freshness}: its numbers must be unknown")
        if self.freshness is Freshness.NEVER and self.last_success_at is not None:
            raise ValueError(f"card {self.id!r} never synced but has a last success time")
        return self


class Health(StrEnum):
    """A project's overall colour on the list."""

    OK = "ok"
    WARN = "warn"
    ALERT = "alert"
    UNKNOWN = "unknown"


class ProjectSummary(_View):
    """A project as listed on the left of the dashboard.

    ``sample`` is true while any of its cards is sample data. ``live`` is true
    exactly when at least one card is real (not sample) and fresh right now: a
    project with no cards, only "Not connected" cards, or only real cards that
    have gone out of date is not live (F21).
    """

    id: str = Field(pattern=_SLUG)
    name: str = Field(min_length=1, max_length=40)
    summary: str = Field(max_length=80)
    health: Health
    escalations: int = Field(ge=0)
    sample: bool
    live: bool = False


def live_of(cards: tuple[Card, ...]) -> bool:
    """True when at least one card is real (not sample) and fresh right now."""
    return any(not card.sample and card.freshness is Freshness.FRESH for card in cards)


class ProjectDetail(_View):
    """Everything the centre of the dashboard shows for one project."""

    project: ProjectSummary
    cards: tuple[Card, ...]

    @model_validator(mode="after")
    def _unique_cards(self) -> ProjectDetail:
        ids = [card.id for card in self.cards]
        if len(ids) != len(set(ids)):
            raise ValueError("card ids must be unique within a project")
        return self


class ModelChoice(_View):
    """One model the chat can switch to (ADR-023: local by default, cloud opt-in)."""

    id: str = Field(pattern=_SLUG)
    label: str = Field(min_length=1, max_length=40)
    where: Literal["local", "cloud"]
    available: bool
    default: bool
    note: str = Field(max_length=120)
    # A cloud model the chat can set up (V1-REVIEW item 7): whose it is, and what it still needs before it
    # answers (its key saved in the vault, the notice that questions and facts go to that company accepted).
    provider: Literal["anthropic", "openai"] | None = None
    needs_key: bool = False
    needs_notice: bool = False


class ModelList(_View):
    """The chat's model menu. Exactly one default, and it is local."""

    models: tuple[ModelChoice, ...]

    @model_validator(mode="after")
    def _one_local_default(self) -> ModelList:
        defaults = [m for m in self.models if m.default]
        if len(defaults) != 1 or defaults[0].where != "local":
            raise ValueError("there must be exactly one default model, and it must be local (ADR-023)")
        return self


class ChatQuestion(_View):
    """One question typed into the chat. Which workspace it is about is in the address, never here."""

    model_id: str = Field(pattern=_SLUG)
    question: str = Field(min_length=1, max_length=2000)


class ChatAskOut(_View):
    """A question the chat asks before it acts (ADR-SEC-019): what would happen, in our own words.

    Only the person's own click on one of the three buttons answers it (``/api/chat/asks/{ask_id}``).
    ``may_always``: "Always allow" may be given for this kind; ``once_needs_passkey``: "Allow once"
    needs Windows Hello.
    """

    ask_id: UUID
    kind: str = Field(min_length=1, max_length=64)
    says: str = Field(min_length=1, max_length=600)  # the setup helper's cards name the project and its cap
    may_always: bool
    once_needs_passkey: bool
    expires_at: datetime
    # The exact text the action would keep, shown word for word before Allow (the chat's reply draft,
    # ADR-SEC-002 amendment e: its body, at most the draft's own limit). Plain text, never markup; None: none.
    quote: str | None = Field(default=None, max_length=CHAT_QUOTE_CHARS)


class ChatDoneOut(_View):
    """An action that ran at once under a standing "Always allow" (ADR-SEC-019), and what it said."""

    kind: str = Field(min_length=1, max_length=64)
    says: str = Field(min_length=1, max_length=300)
    result: str = Field(min_length=1, max_length=300)


class ChatOpenOut(_View):
    """A card that opens one of our screens (ADR-SEC-021): it changes nothing, so nothing is asked.

    Today only the Connect screen, for one service (``connector``) in one project (``project``, its
    address): the person types any key or signs in there, never in the chat.
    """

    kind: str = Field(min_length=1, max_length=64)
    says: str = Field(min_length=1, max_length=600)
    screen: Literal["connect"]
    project: str = Field(pattern=_SLUG, max_length=64)
    connector: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$", max_length=64)  # as the Connect routes


class ChatAnswer(_View):
    """The model's plain-text answer. ``from_sample`` says some facts it saw were sample data.

    ``used`` lists the skills and tools the answer rests on, e.g. ``"Skill: triage-failing-build"``.
    ``asks`` are the actions it wants, each waiting for the person's click; ``done`` ran under a
    standing grant (ADR-SEC-019).
    """

    model_id: str = Field(pattern=_SLUG)
    answer: str = Field(min_length=1, max_length=4000)
    from_sample: bool
    used: tuple[Annotated[str, Field(min_length=1, max_length=120)], ...] = Field(default=(), max_length=8)
    asks: tuple[ChatAskOut, ...] = Field(default=(), max_length=3)
    done: tuple[ChatDoneOut, ...] = Field(default=(), max_length=3)
    opens: tuple[ChatOpenOut, ...] = Field(default=(), max_length=3)  # cards that open a screen (ADR-SEC-021)


class ChatTurnOut(_View):
    """One question and its answer of the conversation going on, as kept (F19 slice 3)."""

    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=4000)
    model_id: str = Field(min_length=1, max_length=64)
    from_sample: bool
    at: datetime


class ChatThreadOut(_View):
    """The conversation a project's chat shows when opened: its turns, oldest first.

    ``kept`` is false when this dashboard keeps no records (no database): the chat starts empty.
    """

    kept: bool
    turns: tuple[ChatTurnOut, ...] = Field(default=(), max_length=50)


class ChatStopped(_View):
    """What Stop did: how many of this chat's questions (being answered, or waiting) were dropped."""

    stopped: int = Field(ge=0)


class ChatEnded(_View):
    """What New chat did: whether a conversation was going on and is now ended (its record stays)."""

    ended: bool
