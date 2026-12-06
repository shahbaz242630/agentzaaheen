"""The email store's own guards that refuse before any database call (ADR-045 E1)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.sdk.email import MailMessage
from agentzaaheen.core.store.db import Scoped
from agentzaaheen.core.store.email import MAX_BATCH, EmailMessages, _history

AT = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


class _Scope:
    """Just enough of a workspace handle: no connection is ever opened by these guards."""

    tenant_id = uuid4()

    def require_workspace(self) -> UUID:
        return uuid4()


def test_a_history_id_is_digits_only_or_nothing() -> None:
    assert _history(None) is None
    assert _history("12345") == "12345"
    for bad in ("", "12a", "1" * 21, "-1"):
        with pytest.raises(ValueError, match="history id"):
            _history(bad)


def test_a_poll_saves_at_most_one_batch_before_touching_the_database() -> None:
    store = EmailMessages(cast(Scoped, _Scope()))
    too_many = cast(list[MailMessage], [object()] * (MAX_BATCH + 1))
    with pytest.raises(ValueError, match="at most"):
        asyncio.run(store.save_poll("gmail", too_many, history_id=None, code="email.read", at=AT, audit=None))
