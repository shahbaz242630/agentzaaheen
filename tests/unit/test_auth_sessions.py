"""Dashboard sessions (ADR-SEC-010): 3 hours idle, 12 hours at most, 3 per person, kept only as hashes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from agentzaaheen.core.auth import IDLE_AFTER, LONGEST, MAX_LIVE, SessionCheck, Sessions, SignInWait

START = datetime(2026, 10, 29, 9, 0, tzinfo=UTC)
USER = UUID("0f0f0f0f-0000-4000-8000-0000000000aa")  # made up: who signed in


def test_a_session_says_who_signed_in_even_once_it_has_lapsed() -> None:
    clock = Clock()
    sessions = Sessions(clock)
    other = UUID("0f0f0f0f-0000-4000-8000-0000000000bb")
    mine, theirs = sessions.start(USER).token, sessions.start(other).token
    assert (sessions.who(mine), sessions.who(theirs)) == (USER, other)
    assert sessions.who(None) is None
    assert sessions.who(mine + "x") is None
    clock.now += IDLE_AFTER
    assert sessions.who(mine) == USER  # asked before check() ends it, so its end can say whose it was
    assert sessions.check(mine, active=False) is SessionCheck.IDLE
    assert sessions.who(mine) is None


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


def test_a_new_session_is_live_and_an_unknown_or_missing_token_is_not() -> None:
    sessions = Sessions(Clock())
    token = sessions.start(USER).token
    assert sessions.check(token, active=False) is SessionCheck.LIVE
    assert sessions.check(token + "x", active=False) is SessionCheck.NONE
    assert sessions.check(None, active=False) is SessionCheck.NONE
    assert sessions.check("", active=False) is SessionCheck.NONE


def test_only_a_hash_of_the_token_is_kept() -> None:
    sessions = Sessions(Clock())
    token = sessions.start(USER).token
    assert len(token) >= 40  # 32 random bytes
    assert token not in repr(vars(sessions))


def test_idle_for_3_hours_ends_it_and_it_stays_ended() -> None:
    clock = Clock()
    sessions = Sessions(clock)
    token = sessions.start(USER).token
    clock.now += IDLE_AFTER - timedelta(seconds=1)
    assert sessions.check(token, active=False) is SessionCheck.LIVE
    clock.now += timedelta(seconds=1)
    assert sessions.check(token, active=False) is SessionCheck.IDLE
    assert sessions.check(token, active=True) is SessionCheck.NONE


def test_only_a_persons_action_restarts_the_idle_hours() -> None:
    clock = Clock()
    sessions = Sessions(clock)
    token = sessions.start(USER).token
    clock.now += timedelta(hours=2)
    assert sessions.check(token, active=False) is SessionCheck.LIVE  # an automatic call: no restart
    clock.now += timedelta(hours=1)
    assert sessions.check(token, active=True) is SessionCheck.IDLE

    token = sessions.start(USER).token
    clock.now += timedelta(hours=2)
    assert sessions.check(token, active=True) is SessionCheck.LIVE  # a click: 3 more hours from here
    clock.now += timedelta(hours=2)
    assert sessions.check(token, active=False) is SessionCheck.LIVE


def test_12_hours_ends_it_however_busy() -> None:
    clock = Clock()
    sessions = Sessions(clock)
    token = sessions.start(USER).token
    while clock.now - START < LONGEST - timedelta(hours=1):
        clock.now += timedelta(hours=1)
        assert sessions.check(token, active=True) is SessionCheck.LIVE
    clock.now = START + LONGEST
    assert sessions.check(token, active=True) is SessionCheck.LIMIT


def test_a_fourth_session_ends_the_oldest() -> None:
    clock = Clock()
    sessions = Sessions(clock)
    tokens = []
    for _ in range(MAX_LIVE):
        started = sessions.start(USER)
        assert not started.ended_oldest
        tokens.append(started.token)
        clock.now += timedelta(minutes=1)
    newest = sessions.start(USER)
    assert newest.ended_oldest
    assert sessions.check(tokens[0], active=False) is SessionCheck.NONE
    assert all(sessions.check(t, active=False) is SessionCheck.LIVE for t in [*tokens[1:], newest.token])
    assert sessions.live() == MAX_LIVE


def test_each_person_has_their_own_three_sessions() -> None:
    """ADR-042: one person signing in on a 4th device ends their own oldest, never someone else's."""
    clock = Clock()
    sessions = Sessions(clock)
    other = UUID("0f0f0f0f-0000-4000-8000-0000000000bb")
    theirs = sessions.start(other).token  # the oldest of all, but not this person's
    clock.now += timedelta(minutes=1)
    mine = []
    for _ in range(MAX_LIVE):
        mine.append(sessions.start(USER).token)
        clock.now += timedelta(minutes=1)
    assert sessions.live() == MAX_LIVE + 1
    fourth = sessions.start(USER)
    assert fourth.ended_oldest
    assert sessions.check(theirs, active=False) is SessionCheck.LIVE
    assert sessions.check(mine[0], active=False) is SessionCheck.NONE
    assert sessions.who(fourth.token) == USER


def test_signing_out_ends_only_that_session() -> None:
    sessions = Sessions(Clock())
    one, two = sessions.start(USER).token, sessions.start(USER).token
    assert sessions.end(one)
    assert not sessions.end(one)
    assert not sessions.end(None)
    assert sessions.check(one, active=False) is SessionCheck.NONE
    assert sessions.check(two, active=False) is SessionCheck.LIVE


def test_each_token_is_new() -> None:
    sessions = Sessions(Clock())
    assert len({sessions.start(USER).token for _ in range(MAX_LIVE)}) == MAX_LIVE


def test_five_failures_in_10_minutes_make_sign_in_wait_1_minute() -> None:
    clock = Clock()
    wait = SignInWait(clock)
    assert [wait.failed() for _ in range(4)] == [False] * 4
    assert not wait.waiting()
    assert wait.failed()
    assert wait.waiting()
    clock.now += timedelta(seconds=59)
    assert wait.waiting()
    clock.now += timedelta(seconds=1)
    assert not wait.waiting()
    assert not wait.failed()  # the count started again


def test_failures_spread_over_more_than_10_minutes_never_wait() -> None:
    clock = Clock()
    wait = SignInWait(clock)
    for _ in range(10):
        assert not wait.failed()
        clock.now += timedelta(minutes=3)
    assert not wait.waiting()


def test_a_good_sign_in_clears_the_count() -> None:
    wait = SignInWait(Clock())
    for _ in range(4):
        wait.failed()
    wait.succeeded()
    assert not wait.failed()


def test_a_session_keeps_the_host_it_was_started_at_and_ends_with_it() -> None:
    other = UUID("0f0f0f0f-0000-4000-8000-0000000000bb")
    sessions = Sessions(Clock())
    here = sessions.start(USER).token
    there = sessions.start(USER, "team.example.com").token
    theirs = sessions.start(other, "team.example.com").token
    assert [sessions.host_of(t) for t in (here, there, "nope", None)] == [
        "localhost",
        "team.example.com",
        None,
        None,
    ]
    assert sorted(sessions.end_at("team.example.com")) == sorted([USER, other])
    assert sessions.check(there, active=False) is SessionCheck.NONE
    assert sessions.check(theirs, active=False) is SessionCheck.NONE
    assert sessions.check(here, active=False) is SessionCheck.LIVE  # localhost is untouched
    assert sessions.end_at("team.example.com") == []
