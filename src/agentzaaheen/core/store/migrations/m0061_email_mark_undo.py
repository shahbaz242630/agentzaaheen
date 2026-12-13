"""Migration 0061: a person can take back their own mark on an email (Undo; the Chairman, 12 Dec 2026).

0059 kept a "dealt with" / "not important" mark for good, so a wrong click could never be undone: the email
stayed off the Email tab's "Needs you" list and Home's "Action required". Now an owner or admin can take a
mark back (Undo right after the click, or Unmark later in the "Marked" list): the app may **delete** a mark
row, and the email waits for a person again (``WAITING_FOR_A_PERSON``). Nothing else changes:

- the app still never **updates** a mark (a mark is given or taken back, never rewritten);
- the email's class (``email_classifications``) is untouched, as before;
- every mark and every taking-back is audited by the code in the same transaction (``email.marked``,
  ``email.unmarked``), so the audit log keeps the whole history, as for ``no_customer_names`` (0051).

The wall (row-level security) is unchanged: a delete only ever sees the marks of its own workspace.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "email_mark_undo"

SQL = r"""
GRANT DELETE ON agentzaaheen.email_marks TO agentzaaheen_app;
"""
