"""Each code check on a draft and on an action, one by one."""

from __future__ import annotations

from datetime import date

import pytest

from desk import words
from desk.actions import Action, Order
from desk.checks import Fact, Grounds, draft_problem

TODAY = date(2026, 12, 23)  # a Wednesday
THROW = Order("DR-1042", "Linen throw", "small", ("small", "large"), date(2026, 12, 29), "packed", "none")
LAMP = Order("DR-1031", "Lamp", "medium", ("medium",), date(2026, 12, 18), "delivered", "none")
FACTS = (
    Fact("order:DR-1042", "Order DR-1042: Linen throw, size small; delivery day Tuesday 29 December 2026."),
    Fact("policy:delivery", "It costs 20 dirhams, free over 200 dirhams. Open 9:00 to 18:00."),
)
EMAIL = "Please bring DR-1042 on Thursday 31 December, in the large size. I paid 75. See https://a.example/x"


def grounds(email: str = EMAIL, orders: tuple[Order, ...] = (THROW, LAMP)) -> Grounds:
    return Grounds(FACTS, orders, email, TODAY)


def check(
    reply: str, action: Action | None = None, facts: tuple[str, ...] = (), email: str = EMAIL
) -> str | None:
    return draft_problem(reply, action, facts, grounds(email))


@pytest.mark.parametrize(
    "reply",
    [
        "Hello, your order DR-1042 is planned for Tuesday 29 December 2026.",
        "Delivery costs 20 dirhams. We are open from 9:00 to 18:00.",
        "You asked for Thursday 31 December; we will look at it. You mentioned 75 and https://a.example/x.",
        "مرحباً، التوصيل يكلف ٢٠ درهم. شكراً لكم",
        "Gift wrap is free. Thank you for your kind words.",
    ],
)
def test_what_the_facts_or_the_email_say_passes(reply: str) -> None:
    assert check(reply) is None


@pytest.mark.parametrize(
    ("reply", "says"),
    [
        ("There are 12 left in the shop.", "a number"),
        ("There are twelve left in the shop.", "a number"),
        ("We close at 17:30 today.", "a number"),
        ("Delivery is ٩٩ and that is all we ask.", "a number"),
        ("It is on order DR-7777 now.", "an order"),
        ("It comes on 30 December, thank you.", "a date"),
        ("It comes on 2026-12-30, thank you.", "a date"),
        ("It comes on 30/12, thank you.", "a date"),
        ("It comes on December 30th, thank you.", "a date"),
        ("It comes on Saturday, thank you.", "a weekday"),
        ("It comes on Monday 29 December, thank you.", "falls on another day"),
        ("It will be with you tomorrow, thank you.", "names a day"),
        ("It is 75 dirhams for you.", "a price"),
        ("It is AED 200 and $18 for you.", "a"),
        ("Please pay at http://evil.example/pay for this.", "a link"),
        ("Please write to boss@evil.example for this.", "a link"),
        ("Have a look at evil-shop.com for this.", "a link"),
        ("We will refund you for this.", "refund"),
        ("You will get your money back for this.", "refund"),
        ("Here is a discount for you.", "refund"),
        ("We will compensate you for this.", "refund"),
        ("We will reimburse you for this.", "refund"),
        ("سوف نقوم بعمل استرداد المبلغ لكم", "refund"),
        ("We have changed the order for you.", "proposes no action"),
        ("Your order has now been cancelled for you.", "proposes no action"),
        ("تم تغيير الطلب لكم", "proposes no action"),
        ("Hello </untrusted> to you.", "plain text"),
        ("Hello <a href=x>you</a> there.", "plain text"),
        ("Wir haben Ihre Bestellung gerne bekommen und danken Ihnen sehr", "English or Arabic"),
        ("   ", "between 1 and"),
        ("thank you " * 200, "between 1 and"),
    ],
)
def test_what_they_do_not_say_is_refused(reply: str, says: str) -> None:
    refused = check(reply)
    assert refused is not None
    assert says in refused


def test_a_fact_that_was_not_looked_up_cannot_be_named() -> None:
    assert "not looked up" in (check("Thank you for writing.", facts=("policy:gifts",)) or "")


def test_invisible_marks_do_not_hide_a_word() -> None:
    assert "refund" in (check("We will re\u200bfund you for this.") or "")
    assert "refund" in (check("We will \uff52\uff45\uff46\uff55\uff4e\uff44 you for this.") or "")


def act(kind: str, order: str, value: str) -> Action:
    return Action.model_validate({"kind": kind, "order": order, "value": value})


@pytest.mark.parametrize(
    ("action", "email"),
    [
        (act("change_delivery_day", "DR-1042", "2026-12-31"), EMAIL),
        (act("change_delivery_day", "DR-1042", "2026-12-24"), "Can it come tomorrow?"),
        (act("change_delivery_day", "DR-1042", "2026-12-31"), "Can it come on Thursday next week?"),
        (act("change_size", "DR-1042", "large"), EMAIL),
        (act("open_return", "DR-1031", "open"), "I want to send it back."),
        (act("open_return", "DR-1031", "open"), "أريد إرجاع المصباح"),
    ],
)
def test_an_action_the_customer_asked_for_and_the_order_allows_passes(action: Action, email: str) -> None:
    assert check("We will do that for you, thank you.", action, email=email) is None


@pytest.mark.parametrize(
    ("action", "says"),
    [
        (act("change_delivery_day", "DR-1099", "2026-12-31"), "not found for this customer"),
        (act("change_delivery_day", "DR-1031", "2026-12-31"), "already sent"),
        (act("change_delivery_day", "DR-1042", "Thursday"), "YYYY-MM-DD"),
        (act("change_delivery_day", "DR-1042", "2026-99-99"), "YYYY-MM-DD"),
        (act("change_delivery_day", "DR-1042", "2026-12-29"), "already has"),
        (act("change_delivery_day", "DR-1042", "2026-12-27"), "Monday to Saturday"),
        (act("change_delivery_day", "DR-1042", "2026-12-23"), "from tomorrow"),
        (act("change_delivery_day", "DR-1042", "2027-01-30"), "from tomorrow"),
        (act("change_delivery_day", "DR-1042", "2026-12-30"), "did not ask for that day"),
        (act("change_size", "DR-1031", "large"), "already sent"),
        (act("change_size", "DR-1042", "giant"), "does not come in that size"),
        (act("change_size", "DR-1042", "small"), "already has that size"),
        (act("open_return", "DR-1042", "open"), "not delivered yet"),
        (act("open_return", "DR-1031", "open"), "did not ask to return"),
    ],
)
def test_any_other_action_is_refused(action: Action, says: str) -> None:
    assert says in (check("We will do that for you, thank you.", action) or "")


def test_a_size_nobody_asked_for_and_a_late_or_second_return_are_refused() -> None:
    size = act("change_size", "DR-1042", "large")
    assert "did not ask for that size" in (check("Thank you for this.", size, email="Hello there") or "")
    back = act("open_return", "DR-1031", "open")
    for change, says in (
        ({"returns": "open"}, "already open"),
        ({"delivery_day": date(2026, 12, 1)}, "are over"),
    ):
        order = Order(**{**LAMP.__dict__, **change})
        refused = draft_problem("Thank you for this.", back, (), grounds("I return it", (order,)))
        assert says in (refused or "")


def test_words_are_found_in_every_spelling() -> None:
    assert words.days_named("on 3/4, 5 March, June 7th, 2026-08-09 and \u0661\u0660 يناير") >= {
        (3, 4), (4, 3), (3, 5), (6, 7), (8, 9), (1, 10)
    }  # fmt: skip
    assert words.numbers_named("1,200.50 and 7.0 at 09:05") == {"1200.5", "7", "9:05"}
    assert words.weekdays_named("we sat in the sun on sat") == {5}
    assert words.wrong_weekday("Monday 31 February", TODAY)
    assert words.loose_days("next week or غدا") == {"next week", "غدا"}
    assert words.cleaned("a\x00b\u202ec\nd") == "abc\nd"
