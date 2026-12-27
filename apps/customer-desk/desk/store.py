"""The SQLite file: every desk's data and the spend totals.

Rules kept here, below every route:

- **One desk only.** Every read and write of a desk's data takes the desk's id and
  puts it in the SQL. An id of another desk's row finds nothing.
- **Nothing leaves without approval.** Two triggers refuse a row in ``outbox``, or a
  change to an order, that does not point at an approved proposal of the same desk
  with the same digest; one proposal can be sent once (``UNIQUE``).
- **Spend outlives desks.** ``spend`` has no link to ``desks``: deleting a desk gives
  no money back.

One process uses the file; a lock keeps its threads apart, and each change is one
``BEGIN IMMEDIATE`` transaction, so a second process could not break the totals either.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

type Row = sqlite3.Row
type Value = str | int | float | None

MAX_HISTORY_KEPT, MAX_STEPS_KEPT = 1_000, 100  # the oldest go first
# Columns a file from an earlier version may not have yet: table, column, and what it is.
_ADDED = (
    ("chat", "scope", "TEXT NOT NULL DEFAULT ''"),
    ("setup", "what", "TEXT"),
    ("setup", "how", "TEXT"),
    ("setup", "pillars", "TEXT NOT NULL DEFAULT '{}'"),
    ("setup", "samples", "TEXT NOT NULL DEFAULT '[]'"),
    ("files", "closed", "INTEGER NOT NULL DEFAULT 0"),
    ("proposals", "made_at", "TEXT"),
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS desks (
    id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, ends_at TEXT NOT NULL,
    typed INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1,
    sealed INTEGER NOT NULL DEFAULT 0, price_list TEXT, visitor TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'guest' CHECK (role IN ('guest', 'organiser')),
    used_at TEXT NOT NULL DEFAULT '', free_runs INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE TABLE IF NOT EXISTS emails (
    id TEXT PRIMARY KEY, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, place INTEGER NOT NULL,
    from_name TEXT NOT NULL, sender TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
headers TEXT NOT NULL DEFAULT '{}', trap INTEGER NOT NULL DEFAULT 0,
    received_at TEXT NOT NULL, source TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'new', level TEXT, category TEXT NOT NULL DEFAULT '',
    why TEXT NOT NULL DEFAULT '[]', seconds REAL, cost_micro INTEGER NOT NULL DEFAULT 0,
    not_important INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX IF NOT EXISTS emails_desk ON emails (desk_id, place);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    email_id TEXT NOT NULL REFERENCES emails(id) ON DELETE CASCADE, at TEXT NOT NULL, kind TEXT NOT NULL,
    text TEXT NOT NULL, by TEXT NOT NULL, detail TEXT
) STRICT;
CREATE INDEX IF NOT EXISTS steps_desk ON steps (desk_id, id);
CREATE INDEX IF NOT EXISTS steps_email ON steps (email_id, id);
CREATE TABLE IF NOT EXISTS orders (
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, number TEXT NOT NULL, owner TEXT NOT NULL,
    customer TEXT NOT NULL, item TEXT NOT NULL, size TEXT NOT NULL, sizes TEXT NOT NULL,
    delivery_day TEXT NOT NULL, status TEXT NOT NULL, returns TEXT NOT NULL, proposal_id TEXT,
    PRIMARY KEY (desk_id, number)
) STRICT;
CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'reply' CHECK (kind IN ('reply', 'site_change', 'post')),
    email_id TEXT REFERENCES emails(id) ON DELETE CASCADE, target TEXT, after TEXT,
    recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, action TEXT, action_order TEXT,
    facts TEXT NOT NULL, digest TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'approved', 'turned_down')),
    made_at TEXT,
    CHECK ((kind = 'reply') = (email_id IS NOT NULL))
) STRICT;
CREATE INDEX IF NOT EXISTS proposals_email ON proposals (desk_id, email_id);
CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    email_id TEXT NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
    proposal_id TEXT NOT NULL UNIQUE REFERENCES proposals(id) ON DELETE CASCADE,
    digest TEXT NOT NULL, recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
    sent_at TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS lessons (
    id TEXT PRIMARY KEY, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, sender TEXT NOT NULL,
    text TEXT NOT NULL, evidence TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'proposed'
    CHECK (state IN ('proposed', 'active', 'off')), used INTEGER NOT NULL DEFAULT 0,
    UNIQUE (desk_id, sender)
) STRICT;
CREATE TABLE IF NOT EXISTS board_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    work TEXT NOT NULL, maker TEXT NOT NULL CHECK (maker IN ('customers', 'marketing')), title TEXT NOT NULL,
    email_id TEXT REFERENCES emails(id) ON DELETE CASCADE,
    proposal_id TEXT REFERENCES proposals(id) ON DELETE CASCADE, try INTEGER NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('ready', 'needs_changes', 'left_out')), points TEXT NOT NULL,
    draft TEXT NOT NULL, code TEXT, at TEXT NOT NULL, cost_micro INTEGER NOT NULL, seconds REAL NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS board_reviews_desk ON board_reviews (desk_id, id);
CREATE TABLE IF NOT EXISTS drafts_before_edit (
    proposal_id TEXT PRIMARY KEY REFERENCES proposals(id) ON DELETE CASCADE,
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, body TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    proposal_id TEXT NOT NULL REFERENCES proposals(id) ON DELETE CASCADE, about TEXT NOT NULL,
    evidence TEXT NOT NULL, UNIQUE (proposal_id, about)
) STRICT;
CREATE INDEX IF NOT EXISTS corrections_about ON corrections (desk_id, about);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    at TEXT NOT NULL, by TEXT NOT NULL, text TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS history_desk ON history (desk_id, id);
CREATE TABLE IF NOT EXISTS setup (
    desk_id TEXT PRIMARY KEY REFERENCES desks(id) ON DELETE CASCADE,
    stage TEXT NOT NULL DEFAULT 'welcome'
    CHECK (stage IN ('welcome', 'scout', 'team', 'connections', 'workspace')),
    source TEXT, result TEXT, approved_at TEXT,
    what TEXT, how TEXT, pillars TEXT NOT NULL DEFAULT '{}',
    samples TEXT NOT NULL DEFAULT '[]'
) STRICT;
CREATE TABLE IF NOT EXISTS last_run (
    desk_id TEXT PRIMARY KEY REFERENCES desks(id) ON DELETE CASCADE, jobs TEXT NOT NULL,
    seconds REAL NOT NULL, cost_micro INTEGER NOT NULL, calls INTEGER NOT NULL, ended_at TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS chat (
    place INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, at TEXT NOT NULL,
    by TEXT NOT NULL, text TEXT NOT NULL, state TEXT NOT NULL
    CHECK (state IN ('thinking', 'done', 'failed')),
    held_back TEXT NOT NULL DEFAULT '[]', model TEXT,
    sources TEXT NOT NULL DEFAULT '[]', action TEXT, seconds REAL,
    cost_micro INTEGER NOT NULL DEFAULT 0, scope TEXT NOT NULL DEFAULT ''
) STRICT;
CREATE INDEX IF NOT EXISTS chat_desk ON chat (desk_id, place);
CREATE TABLE IF NOT EXISTS brought (
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, place INTEGER NOT NULL, name TEXT NOT NULL,
    text TEXT NOT NULL, PRIMARY KEY (desk_id, place)
) STRICT;
CREATE TABLE IF NOT EXISTS team (
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, area TEXT NOT NULL, is_on INTEGER NOT NULL,
    reason TEXT, quote TEXT, file TEXT, PRIMARY KEY (desk_id, area)
) STRICT;
CREATE TABLE IF NOT EXISTS connections (
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, id TEXT NOT NULL, is_on INTEGER NOT NULL,
    reason TEXT, quote TEXT, file TEXT, PRIMARY KEY (desk_id, id)
) STRICT;
CREATE TABLE IF NOT EXISTS jobs (
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, job TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'new', seconds REAL, cost_micro INTEGER NOT NULL DEFAULT 0, last_run_at TEXT,
    PRIMARY KEY (desk_id, job)
) STRICT;
CREATE TABLE IF NOT EXISTS job_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    job TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, by TEXT NOT NULL, detail TEXT
) STRICT;
CREATE INDEX IF NOT EXISTS job_steps_desk ON job_steps (desk_id, job, id);
CREATE TABLE IF NOT EXISTS reports (
    desk_id TEXT PRIMARY KEY REFERENCES desks(id) ON DELETE CASCADE, data TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS portal (
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, name TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (desk_id, name)
) STRICT;
CREATE TABLE IF NOT EXISTS site_pages (
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, path TEXT NOT NULL, title TEXT NOT NULL,
    place INTEGER NOT NULL, status INTEGER, PRIMARY KEY (desk_id, path)
) STRICT;
CREATE TABLE IF NOT EXISTS site_blocks (
    id TEXT PRIMARY KEY, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, path TEXT NOT NULL,
    place INTEGER NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, size TEXT NOT NULL, price TEXT NOT NULL,
    to_path TEXT NOT NULL, proposal_id TEXT
) STRICT;
CREATE INDEX IF NOT EXISTS site_blocks_page ON site_blocks (desk_id, path, place);
CREATE TABLE IF NOT EXISTS site_posts (
    id TEXT PRIMARY KEY, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, title TEXT NOT NULL,
    body TEXT NOT NULL, published_at TEXT NOT NULL, proposal_id TEXT NOT NULL UNIQUE, digest TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, kind TEXT NOT NULL,
    path TEXT NOT NULL, page_title TEXT NOT NULL, block_id TEXT NOT NULL, text TEXT NOT NULL,
    before TEXT NOT NULL, after TEXT, state TEXT NOT NULL
    CHECK (state IN ('waiting', 'fixed', 'turned_down', 'owner')), proposal_id TEXT
) STRICT;
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY, desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE, name TEXT NOT NULL,
    kind TEXT NOT NULL, text TEXT NOT NULL, size INTEGER NOT NULL, added_at TEXT NOT NULL,
    source TEXT NOT NULL, lines INTEGER NOT NULL, prices INTEGER NOT NULL, withheld INTEGER NOT NULL,
    usable TEXT NOT NULL, words TEXT NOT NULL, closed INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX IF NOT EXISTS files_desk ON files (desk_id);
CREATE TABLE IF NOT EXISTS list_readings (
    file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    desk_id TEXT NOT NULL REFERENCES desks(id) ON DELETE CASCADE,
    by TEXT NOT NULL CHECK (by IN ('rules', 'both', 'ai')), final INTEGER NOT NULL,
    offers TEXT NOT NULL, doubt TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS spend (
    id INTEGER PRIMARY KEY AUTOINCREMENT, desk_id TEXT NOT NULL, day TEXT NOT NULL,
    reserved_micro INTEGER NOT NULL CHECK (reserved_micro > 0 OR note = 'own server'),
    settled_micro INTEGER CHECK (settled_micro >= 0), note TEXT NOT NULL DEFAULT '',
    visitor TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'guest'
) STRICT;
CREATE INDEX IF NOT EXISTS spend_desk ON spend (desk_id);
CREATE INDEX IF NOT EXISTS spend_day ON spend (day);
CREATE INDEX IF NOT EXISTS spend_visitor ON spend (visitor, day);
CREATE TABLE IF NOT EXISTS visits (
    day TEXT NOT NULL, visitor TEXT NOT NULL, desks INTEGER NOT NULL, PRIMARY KEY (day, visitor)
) STRICT;
CREATE TABLE IF NOT EXISTS salt (value TEXT NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS spend_warned (
    period TEXT NOT NULL, percent INTEGER NOT NULL, PRIMARY KEY (period, percent)
) STRICT;

CREATE TRIGGER IF NOT EXISTS outbox_needs_approval BEFORE INSERT ON outbox
WHEN NOT EXISTS (
    SELECT 1 FROM proposals p WHERE p.id = NEW.proposal_id AND p.desk_id = NEW.desk_id
    AND p.email_id = NEW.email_id AND p.kind = 'reply' AND p.state = 'approved' AND p.digest = NEW.digest
    AND p.recipient = NEW.recipient AND p.subject = NEW.subject AND p.body = NEW.body)
BEGIN SELECT RAISE(ABORT, 'send.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS outbox_is_final BEFORE UPDATE ON outbox
BEGIN SELECT RAISE(ABORT, 'send.final'); END;
CREATE TRIGGER IF NOT EXISTS orders_need_approval BEFORE UPDATE ON orders
WHEN NEW.proposal_id IS NULL OR NEW.proposal_id IS OLD.proposal_id OR NOT EXISTS (
    SELECT 1 FROM proposals p WHERE p.id = NEW.proposal_id AND p.desk_id = NEW.desk_id
    AND p.kind = 'reply' AND p.state = 'approved' AND p.action_order = NEW.number
    AND NOT EXISTS (SELECT 1 FROM outbox o WHERE o.proposal_id = p.id))
BEGIN SELECT RAISE(ABORT, 'act.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS proposals_closed_stay_closed BEFORE UPDATE ON proposals
WHEN OLD.state != 'open'
BEGIN SELECT RAISE(ABORT, 'proposal.used'); END;

-- The website: built once, then sealed. A sealed one changes only as an approved, unused proposal says,
-- and goes only with its whole desk.
CREATE TRIGGER IF NOT EXISTS seal_holds BEFORE UPDATE OF sealed ON desks WHEN NEW.sealed < OLD.sealed
BEGIN SELECT RAISE(ABORT, 'site.sealed'); END;
CREATE TRIGGER IF NOT EXISTS pages_are_final BEFORE INSERT ON site_pages
WHEN (SELECT sealed FROM desks WHERE id = NEW.desk_id) = 1
BEGIN SELECT RAISE(ABORT, 'site.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS page_words_are_final BEFORE UPDATE ON site_pages
WHEN NEW.path IS NOT OLD.path OR NEW.title IS NOT OLD.title OR NEW.desk_id IS NOT OLD.desk_id
BEGIN SELECT RAISE(ABORT, 'site.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS pages_stay BEFORE DELETE ON site_pages
WHEN EXISTS (SELECT 1 FROM desks WHERE id = OLD.desk_id)
BEGIN SELECT RAISE(ABORT, 'site.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS blocks_are_final BEFORE INSERT ON site_blocks
WHEN (SELECT sealed FROM desks WHERE id = NEW.desk_id) = 1
BEGIN SELECT RAISE(ABORT, 'site.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS blocks_need_approval BEFORE UPDATE ON site_blocks
WHEN NEW.proposal_id IS NULL OR NEW.proposal_id IS OLD.proposal_id
    OR NEW.id IS NOT OLD.id OR NEW.desk_id IS NOT OLD.desk_id OR NEW.path IS NOT OLD.path
    OR NEW.place IS NOT OLD.place OR NEW.kind IS NOT OLD.kind OR NEW.text IS NOT OLD.text
    OR NEW.size IS NOT OLD.size OR (NEW.price IS NOT OLD.price AND OLD.kind != 'product')
    OR (NEW.to_path IS NOT OLD.to_path AND OLD.kind != 'link')
    OR EXISTS (SELECT 1 FROM site_blocks b WHERE b.proposal_id = NEW.proposal_id)
    OR NOT EXISTS (
        SELECT 1 FROM proposals p WHERE p.id = NEW.proposal_id AND p.desk_id = NEW.desk_id
        AND p.kind = 'site_change' AND p.state = 'approved' AND p.target = NEW.id
        AND p.after = CASE OLD.kind WHEN 'product' THEN NEW.price ELSE NEW.to_path END)
BEGIN SELECT RAISE(ABORT, 'site.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS blocks_stay BEFORE DELETE ON site_blocks
WHEN EXISTS (SELECT 1 FROM desks WHERE id = OLD.desk_id)
BEGIN SELECT RAISE(ABORT, 'site.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS posts_need_approval BEFORE INSERT ON site_posts
WHEN NOT EXISTS (
    SELECT 1 FROM proposals p WHERE p.id = NEW.proposal_id AND p.desk_id = NEW.desk_id AND p.kind = 'post'
    AND p.state = 'approved' AND p.digest = NEW.digest AND p.subject = NEW.title AND p.body = NEW.body)
BEGIN SELECT RAISE(ABORT, 'site.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS posts_are_final BEFORE UPDATE ON site_posts
BEGIN SELECT RAISE(ABORT, 'site.not_approved'); END;
CREATE TRIGGER IF NOT EXISTS posts_stay BEFORE DELETE ON site_posts
WHEN EXISTS (SELECT 1 FROM desks WHERE id = OLD.desk_id)
BEGIN SELECT RAISE(ABORT, 'site.not_approved'); END;
"""


class Tx:
    """One open transaction: run SQL, read rows. Only :meth:`Store.tx` makes one."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def run(self, sql: str, *values: Value) -> int:
        """Run one statement; how many rows it changed."""
        return self._connection.execute(sql, values).rowcount

    def one(self, sql: str, *values: Value) -> Row | None:
        """The first row, or ``None``."""
        row: Row | None = self._connection.execute(sql, values).fetchone()
        return row

    def all(self, sql: str, *values: Value) -> Sequence[Row]:
        """Every row."""
        return self._connection.execute(sql, values).fetchall()

    def number(self, sql: str, *values: Value) -> int:
        """The one whole number a query gives."""
        row = self.one(sql, *values)
        return 0 if row is None or row[0] is None else int(row[0])

    def history(self, desk_id: str, at: datetime, by: str, text: str) -> None:
        """Add one line to a desk's history and tell its page that something changed."""
        self.run(
            "INSERT INTO history (desk_id, at, by, text) VALUES (?, ?, ?, ?)", desk_id, stamp(at), by, text
        )
        self.run(
            "DELETE FROM history WHERE desk_id = ? AND id <= "
            "(SELECT id FROM history WHERE desk_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
            desk_id, desk_id, MAX_HISTORY_KEPT,
        )  # fmt: skip
        self.touch(desk_id)

    def step(  # noqa: PLR0913  # one field each
        self,
        desk_id: str,
        email_id: str,
        at: datetime,
        kind: str,
        text: str,
        *,
        by: str,
        detail: str | None = None,
    ) -> None:
        """Add one visible step to an email, and the same line to the history."""
        found = self.one("SELECT subject FROM emails WHERE id = ? AND desk_id = ?", email_id, desk_id)
        if found is None:  # the desk was started again meanwhile
            return
        self.run(
            "INSERT INTO steps (desk_id, email_id, at, kind, text, by, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
            desk_id, email_id, stamp(at), kind, text, by, detail,
        )  # fmt: skip
        self.run(
            "DELETE FROM steps WHERE email_id = ? AND id <= "
            "(SELECT id FROM steps WHERE email_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
            email_id, email_id, MAX_STEPS_KEPT,
        )  # fmt: skip
        self.history(desk_id, at, by, f"{found['subject'][:80]}: {text}")

    def job_step(  # noqa: PLR0913  # one field each
        self,
        desk_id: str,
        job: str,
        at: datetime,
        kind: str,
        text: str,
        *,
        by: str,
        detail: str | None = None,
    ) -> None:
        """Add one visible step to a job (website, content, report), and the same line to the history."""
        self.run(
            "INSERT INTO job_steps (desk_id, job, at, kind, text, by, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
            desk_id, job, stamp(at), kind, text, by, detail,
        )  # fmt: skip
        self.run(
            "DELETE FROM job_steps WHERE desk_id = ? AND job = ? AND id <= "
            "(SELECT id FROM job_steps WHERE desk_id = ? AND job = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
            desk_id, job, desk_id, job, MAX_STEPS_KEPT,
        )  # fmt: skip
        self.history(desk_id, at, by, f"{job.capitalize()}: {text}")

    def touch(self, desk_id: str) -> None:
        """Move the desk's version on, so its page reads it again."""
        self.run("UPDATE desks SET version = version + 1 WHERE id = ?", desk_id)


class Store:
    """The open file. ``:memory:`` works too (tests, the evaluation)."""

    def __init__(self, path: Path | str) -> None:
        self._lock = threading.RLock()
        self._open = False
        self._connection = sqlite3.connect(path, timeout=2.0, isolation_level=None, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        for pragma in ("journal_mode = WAL", "synchronous = FULL", "foreign_keys = ON", "secure_delete = ON"):
            self._connection.execute(f"PRAGMA {pragma}")
        self._connection.executescript(_SCHEMA)
        with self.tx() as tx:
            for table, column, kind in _ADDED:
                if not any(row["name"] == column for row in tx.all(f"PRAGMA table_info({table})")):
                    tx.run(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            if tx.one("SELECT value FROM salt") is None:
                tx.run("INSERT INTO salt (value) VALUES (?)", secrets.token_hex(32))
            row = tx.one("SELECT value FROM salt")
            self._salt = "" if row is None else str(row["value"])

    def visitor_key(self, address: str) -> str:
        """What a visitor's address is kept as: never the address itself, but the same after a restart."""
        return hashlib.sha256(f"{self._salt}|{address}".encode()).hexdigest()[:32]

    @contextmanager
    def tx(self) -> Iterator[Tx]:
        """One transaction: all of it is kept, or none of it. Never open one inside another."""
        with self._lock:
            if self._open:
                raise RuntimeError("a transaction is already open")
            self._connection.execute("BEGIN IMMEDIATE")
            self._open = True
            try:
                yield Tx(self._connection)
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
            else:
                self._connection.execute("COMMIT")
            finally:
                self._open = False

    def recover(self) -> None:
        """After a restart no agent is at work: emails left half done go back to "new"."""
        with self.tx() as tx:
            tx.run("UPDATE emails SET state = 'new' WHERE state = 'working'")
            tx.run("UPDATE jobs SET state = 'new' WHERE state = 'working'")
            stopped = "The desk was restarted before I could answer. Please ask again."
            tx.run("UPDATE chat SET state = 'failed', text = ? WHERE state = 'thinking'", stopped)

    def close(self) -> None:
        """Close the file."""
        with self._lock:
            self._connection.close()


def stamp(at: datetime) -> str:
    """A time as stored and shown: ISO 8601 with its zone."""
    return at.isoformat(timespec="milliseconds")


def strings(text: str) -> list[str]:
    """A stored JSON list of strings."""
    return [str(item) for item in json.loads(text)]
