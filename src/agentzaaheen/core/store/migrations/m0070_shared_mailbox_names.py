"""Migration 0070: a shared mailbox's display name, shown beside its address (V1 review, 19 Dec 2026).

The owner could not find a shared mailbox on the Email tab by the name everyone knows it by (its address is
not its name). ``email_shared_mailboxes.display_name`` keeps the mailbox's own display name as Microsoft
Graph gives it, read when the address is added, or on a later read for one added before (``NULL``: not
known, so the address is shown alone).

The name is the team's own, but it comes from outside: it is kept on one line with no control characters,
at most 200 characters (the code cleans it the same way first), shown to owners and admins as plain text
only, and never logged. It is written only by the app's own read (``UPDATE`` of this column alone).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "shared_mailbox_names"

SQL = r"""
ALTER TABLE agentzaaheen.email_shared_mailboxes ADD COLUMN display_name text
    CHECK (char_length(display_name) BETWEEN 1 AND 200 AND display_name !~ '[[:cntrl:]]');
GRANT UPDATE (display_name) ON agentzaaheen.email_shared_mailboxes TO agentzaaheen_app;
"""
