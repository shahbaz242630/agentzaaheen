"""The error catalogue: every code we can raise has plain words, and the words are complete."""

from __future__ import annotations

import pytest

from agentzaaheen.core.broker import BrokerErrorCode
from agentzaaheen.core.llm_gateway.ask import DECLINED, UNREACHABLE
from agentzaaheen.core.llm_gateway.board_review import SKIP_CODES
from agentzaaheen.core.llm_gateway.route import Refusal
from agentzaaheen.core.metrics import Freshness, KeyHealth
from agentzaaheen.core.net import RETRY_BUSY, RETRY_SERVER_ERROR, NetErrorCode
from agentzaaheen.core.policy import RunRefusal
from agentzaaheen.core.policy.chains import ChainVerdict
from agentzaaheen.core.policy.data_sources import NOT_CONNECTED
from agentzaaheen.core.policy.email_connect import RECONNECT_CODE, WIDENED_CODE
from agentzaaheen.core.policy.email_send import SendCode
from agentzaaheen.core.policy.name_check import NOT_SAVED, SOURCE_FAILED
from agentzaaheen.core.runner import NEEDS_A_LOOK, TASK_ERROR, RunCode
from agentzaaheen.core.runner.agent_results import CUT_OFF
from agentzaaheen.core.runner.board_decide import BoardCode
from agentzaaheen.core.runner.chain_review import _WAITS
from agentzaaheen.core.runner.chains import FIX_STOPPED, STOP_CODES
from agentzaaheen.core.runner.connections import READ_CRASHED, READ_FAILED
from agentzaaheen.core.runner.email_poll import NO_MAILBOX, NO_TOKEN, REFRESH_REFUSED
from agentzaaheen.core.runner.tool_loop import DECLINED_AGAIN, MODEL_FAILED, MODEL_TIMEOUT
from agentzaaheen.core.scheduler.collect import _CRASHED, _where
from agentzaaheen.core.sdk import KNOWN_CODES, RequestRule, SourceError, SourceErrorCode, explain
from agentzaaheen.core.store import TASK_INTERRUPTED, StoreError, StoreErrorCode
from agentzaaheen.core.vault import VaultErrorCode
from tools.dashboard_ask import AskVerdict
from tools.dashboard_names import KEY_UNOPENED
from tools.dashboard_summaries import NO_TOPIC, UNMAKEABLE

RAISED = sorted(
    {c.value for c in (*NetErrorCode, *SourceErrorCode, *StoreErrorCode, *VaultErrorCode, *BrokerErrorCode)}
    | {h.code for h in KeyHealth if h.severity is not None}
    | {f"freshness.{f.value}" for f in Freshness if not f.usable}
    | {_CRASHED, "policy.bad_switch_row"}
    | {r.value for r in RequestRule}  # an agent's own tool call was wrong (door.failed.args.*)
    | {RETRY_BUSY, RETRY_SERVER_ERROR}  # a retry's log line (the net client)
    | {NO_TOPIC, UNMAKEABLE, "scout.unreadable"}  # the daily summaries (F17 slice 6)
    | {SOURCE_FAILED, NOT_SAVED, KEY_UNOPENED}  # the customer-name check (G24)
    | {r.value for r in Refusal}
    | {UNREACHABLE, DECLINED}  # the model gate and the models' answers
    | {
        READ_FAILED,
        READ_CRASHED,
        REFRESH_REFUSED,
        NO_TOKEN,
        NO_MAILBOX,
        RECONNECT_CODE,
        WIDENED_CODE,
    }  # a connection's last read
    | {SendCode.SHARED_MAILBOX.value}  # a reply to a shared mailbox's email, refused (ADR-SEC-020)
    # how an agent's run or task ended without an answer (its "blocked" note on the board, ADR-049)
    | {c.value for c in RunCode}
    | {r.value for r in RunRefusal}
    | {
        NEEDS_A_LOOK,
        TASK_INTERRUPTED,
        TASK_ERROR,
        NOT_CONNECTED,  # a scheduled task with nothing to work on
        "loop.no_model",
        "loop.no_door",
        MODEL_TIMEOUT,
        MODEL_FAILED,
        DECLINED_AGAIN,
    }
    # why a run of an agent chain stopped (its "stopped" note on the board, ADR-049 slice b): the chain's own
    # codes, and the next agent's ask refused (the run's refusals are above)
    | {c.value for c in STOP_CODES}
    | {AskVerdict.NO_MODEL.value, AskVerdict.BUSY.value, AskVerdict.UNKNOWN_ROLE.value}
    # a chain's schedule that is not a time and 1 to 7 weekdays (ADR-049 slice c)
    | {ChainVerdict.BAD_SCHEDULE.value}
    # why the Board reviewer did not review a finished chain run (its "Not reviewed" note, ADR-049 slice d)
    | set(SKIP_CODES)
    | {FIX_STOPPED}  # sent back by the Board, and the new try did not end in a reviewed result (ADR-051)
    # a scheduled result not reviewed: the Board may not decide there, or it was cut off (0079)
    | {CUT_OFF, *_WAITS.values()}
    # why the Board left a chain result to a person, or paused itself (ADR-051 slice 1)
    | {c.value for c in BoardCode} - {BoardCode.ACCEPTED.value, BoardCode.SENT_BACK.value}
)


def test_every_code_we_raise_is_in_the_catalogue() -> None:
    assert set(RAISED) <= KNOWN_CODES


def test_the_catalogue_has_no_dead_entries() -> None:
    assert set(RAISED) == KNOWN_CODES


@pytest.mark.parametrize("code", RAISED)
@pytest.mark.parametrize("vendor", ["paddle", None])
def test_every_entry_reads_as_finished_sentences(code: str, vendor: str | None) -> None:
    said = explain(code, vendor=vendor)
    assert said.code == code
    for part in (said.what, said.why, said.fix):
        assert part[:1].isupper()
        assert part.endswith(".")
        assert "{" not in part


def test_the_vendor_is_named_and_capitalised() -> None:
    said = explain("source.auth", vendor="paddle")
    assert said.what == "Paddle refused our API key."
    assert "Create a new read-only key in Paddle's settings" in said.fix
    assert explain("net.timeout").what == "The service took too long to answer."
    assert explain("source.auth", vendor="GitHub").what == "GitHub refused our API key."
    assert said.line() == f"{said.what} Why: {said.why} What to do: {said.fix}"


def test_a_refusal_for_customer_data_says_what_to_do_in_plain_words() -> None:
    said = explain("model.customer_data")
    assert "customer's name or details" in said.what
    assert "New chat" in said.fix
    assert "no description" not in said.what


def test_an_unknown_code_still_gets_an_answer() -> None:
    said = explain("net.made_up", vendor="paddle")
    assert said.code == "net.made_up"
    assert "no description" in said.what
    assert "Claude" in said.fix


def test_the_reason_code_prefers_the_lower_layers_detail() -> None:
    plain = SourceError(SourceErrorCode.UNAVAILABLE, "down")
    assert plain.reason_code == "source.unavailable"
    precise = SourceError(SourceErrorCode.UNAVAILABLE, "down", detail_code="net.timeout", status=504)
    assert (precise.reason_code, precise.status) == ("net.timeout", 504)


def test_where_it_failed_is_set_once_by_the_innermost_caller() -> None:
    err = SourceError(SourceErrorCode.AUTH, "no").at("GET /subscriptions", 2, 4)
    assert err.at("read paddle data") is err
    assert (err.operation, err.attempt, err.attempts) == ("GET /subscriptions", 2, 4)


def test_a_database_failure_has_no_network_place() -> None:
    assert _where(StoreError(StoreErrorCode.UNAVAILABLE, "down")) == {}
    assert _where(SourceError(SourceErrorCode.AUTH, "no")) == {}
