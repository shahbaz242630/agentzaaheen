"""The three things the agent may propose to change, and the code's own check that each is possible.

Claude only names an action. Code decides whether the order allows it, whether the
customer really asked for it, and what the card says about it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from desk.store import Row, Tx, strings
from desk.words import SHOP_ZONE, day_text, days_named, plain_text, tomorrow_named, weekdays_named

type ActionKind = Literal["change_delivery_day", "change_size", "open_return"]
RETURN_DAYS = 14
DELIVERY_AHEAD_DAYS = 14
NOT_SENT = frozenset({"received", "packed"})
NO_RETURN, RETURN_OPEN, NOT_RETURNABLE = "none", "open", "not possible (food)"
_SUNDAY = 6
_RETURN_WORDS = re.compile(
    r"\b(?:return|send(?:ing)? (?:it|them|this|these)? ?back|bring(?:ing)? (?:it|them)? ?back)|رجع|رجاع"
)


class Action(BaseModel):
    """One change to one order, as Claude asks for it."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    kind: ActionKind
    order: str = Field(max_length=20)
    value: str = Field(max_length=40)


@dataclass(frozen=True)
class Order:
    """One order of this desk, as the lookup found it."""

    number: str
    item: str
    size: str
    sizes: tuple[str, ...]
    delivery_day: date
    status: str
    returns: str

    @classmethod
    def of(cls, row: Row) -> Order:
        """The order in a stored row."""
        return cls(
            row["number"], row["item"], row["size"], tuple(strings(row["sizes"])),
            date.fromisoformat(row["delivery_day"]), row["status"], row["returns"],
        )  # fmt: skip


def shop_today(now: datetime) -> date:
    """Today at the shop (Dubai)."""
    return now.astimezone(SHOP_ZONE).date()


def order_of(tx: Tx, desk_id: str, number: str, sender: str) -> Order | None:
    """The order with this number on this desk, only when the sender's address owns it."""
    row = tx.one(
        "SELECT * FROM orders WHERE desk_id = ? AND number = ? AND owner = ?",
        desk_id,
        number.strip().upper(),
        sender.strip().lower(),
    )
    return None if row is None else Order.of(row)


def _day(value: str) -> date | None:
    try:
        return date.fromisoformat(value) if len(value) == len("2026-01-31") else None
    except ValueError:
        return None


def _day_problem(  # noqa: PLR0911  # one return per rule
    order: Order, value: str, asked: str | None, today: date
) -> str | None:
    day = _day(value)
    if order.status not in NOT_SENT:
        return "the order was already sent, so its delivery day cannot change"
    if day is None:
        return "the new day must be written as YYYY-MM-DD"
    if day == order.delivery_day:
        return "the order already has that delivery day"
    if not today < day <= today + timedelta(days=DELIVERY_AHEAD_DAYS) or day.weekday() == _SUNDAY:
        return f"the shop delivers Monday to Saturday, from tomorrow to {DELIVERY_AHEAD_DAYS} days ahead"
    if asked is None:
        return None
    named = (day.month, day.day) in days_named(asked) or day.weekday() in weekdays_named(asked)
    if not named and not (tomorrow_named(asked) and day == today + timedelta(days=1)):
        return "the customer did not ask for that day"
    return None


def _size_problem(order: Order, value: str, asked: str | None) -> str | None:
    if order.status not in NOT_SENT:
        return "the order was already sent, so its size cannot change"
    if value not in order.sizes:
        return "the item does not come in that size"
    if value == order.size:
        return "the order already has that size"
    if asked is not None and not re.search(rf"\b{re.escape(value)}\b", plain_text(asked)):
        return "the customer did not ask for that size"
    return None


def _return_problem(order: Order, asked: str | None, today: date) -> str | None:
    if order.status != "delivered":
        return "the order was not delivered yet, so there is nothing to return"
    if order.returns != NO_RETURN:
        return "a return is already open, or this item cannot be returned"
    if not timedelta(0) <= today - order.delivery_day <= timedelta(days=RETURN_DAYS):
        return f"the {RETURN_DAYS} days for a return are over"
    if asked is not None and not _RETURN_WORDS.search(plain_text(asked)):
        return "the customer did not ask to return it"
    return None


def problem(action: Action, orders: Sequence[Order], *, asked: str | None, today: date) -> str | None:
    """Why this action is refused, in words Claude can act on, or ``None`` when it is fine.

    ``orders`` are the ones looked up for this email, so nobody else's order can be named. ``asked`` is
    the customer's own text (``None`` at approval time, when only the order is checked again).
    """
    order = next((o for o in orders if o.number == action.order), None)
    if order is None:
        return "the action names an order that was not found for this customer"
    if action.kind == "change_delivery_day":
        return _day_problem(order, action.value, asked, today)
    if action.kind == "change_size":
        return _size_problem(order, action.value, asked)
    return _return_problem(order, asked, today)


def label(action: Action, order: Order) -> str:
    """What the card says the action does."""
    if action.kind == "change_delivery_day":
        new = day_text(date.fromisoformat(action.value))
        return f"Move the delivery of {order.number} from {day_text(order.delivery_day)} to {new}"
    if action.kind == "change_size":
        return f"Change the size of {order.number} ({order.item}) from {order.size} to {action.value}"
    return f"Open a return for {order.number} ({order.item})"


def carry_out(tx: Tx, desk_id: str, proposal_id: str, action: Action) -> None:
    """Change the order. The database refuses it unless ``proposal_id`` is approved and not yet used."""
    column, value = {
        "change_delivery_day": ("delivery_day", action.value),
        "change_size": ("size", action.value),
        "open_return": ("returns", RETURN_OPEN),
    }[action.kind]
    tx.run(
        f"UPDATE orders SET {column} = ?, proposal_id = ? WHERE desk_id = ? AND number = ?",  # noqa: S608
        value,
        proposal_id,
        desk_id,
        action.order,
    )


def dumped(action: Action | None, words: str | None) -> str | None:
    """The action as stored, with its label."""
    return None if action is None else json.dumps({**action.model_dump(), "label": words}, sort_keys=True)


def loaded(text: str | None) -> Action | None:
    """The stored action, without its label."""
    if text is None:
        return None
    return Action.model_validate({k: v for k, v in json.loads(text).items() if k != "label"})
