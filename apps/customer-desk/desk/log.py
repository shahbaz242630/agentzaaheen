"""What the app writes to its log: a code, plain sentences and counts. Never an email's words.

It uses the platform's one redacting logger. The sentences live here because the
platform's own catalogue lists only events of ``src`` and ``tools``.
"""

from __future__ import annotations

from collections.abc import Mapping

from agentzaaheen.core.sdk import get_logger

# event: (level, what happened and why, what to do next)
EVENTS: Mapping[str, tuple[str, str, str]] = {
    "desk_started": ("info", "Agent Zaaheen's demo started.", "Nothing to do."),
    "desk_opened": ("info", "A visitor signed in and got a fresh desk.", "Nothing to do."),
    "desk_full": (
        "warning",
        "A visitor could not sign in: every desk the settings allow is open.",
        "Wait for desks to end, or raise desks_open in the settings.",
    ),
    "login_refused": ("warning", "A sign-in was refused.", "Look for many of these close together."),
    "desks_ended": ("info", "Desks past their time were deleted.", "Nothing to do."),
    "run_ended": ("info", "The agent finished a run.", "Nothing to do."),
    "email_stopped": (
        "warning",
        "The agent stopped on one email; the owner sees why on the card.",
        "Look up the code. limit.* means a spending cap was reached.",
    ),
    "job_stopped": (
        "warning",
        "The agent had to stop or go on without the AI on one job; the owner sees why on the page.",
        "Look up the code. limit.* means a spending cap was reached.",
    ),
    "board_left_out": (
        "warning",
        "The Board did not read one draft; the owner sees why beside it, and still has to say yes.",
        "Look up the code. board.kept_for_the_work and limit.* mean that a spending cap is near or reached.",
    ),
    "chat_stopped": (
        "warning",
        "The AI gave the chat no usable answer; the page says so.",
        "Look up the code. Nothing to do unless it keeps happening.",
    ),
    "chat_crashed": (
        "error",
        "The chat met an error it did not expect. The page says that there is no answer.",
        "This is a fault in the code: look up the error's type.",
    ),
    "job_crashed": (
        "error",
        "The agent met an error it did not expect on a job. The job was marked failed.",
        "This is a fault in the code: look up the error's type.",
    ),
    "email_crashed": (
        "error",
        "The agent met an error it did not expect on one email. The email was marked failed.",
        "This is a fault in the code: look up the error's type.",
    ),
    "proposal_carried_out": ("info", "An approved reply was put in the simulated inbox.", "Nothing to do."),
    "request_failed": (
        "error",
        "A request failed with an error the app did not expect.",
        "This is a fault in the code: look up the error's type.",
    ),
    "spend_passed": (
        "warning",
        "The demo's spending passed a share of its limit for the day or the month (UTC).",
        "Raise day_usd or month_usd in the settings file and restart, before a judge is stopped.",
    ),
    "secret_missing": (
        "error",
        "A secret file is missing, empty or in the wrong shape.",
        "Check the secret files named in the settings.",
    ),
}


def note(event: str, **fields: str | int | float | bool | None) -> None:
    """Write one line for ``event``. ``fields`` hold codes and counts only."""
    level, what, after = EVENTS[event]
    getattr(get_logger("customer_desk"), level)(event, what=what, next=after, **fields)
