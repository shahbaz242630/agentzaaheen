"""Migration 0062: a name that was never a customer's can be taken off the customer-name list (14 Dec 2026).

0013 kept the customer-name fingerprints insert-only, removed only with their workspace. But the mailbox
reader had learned the names automated senders gave ("GitHub", "Google", a billing service's) and our
own people's, as if they were customers: every cloud chat that named our own tech stack was refused as
customer data. The reader no longer learns those; the prints it already saved must go. Now the app may
**delete** a print row, named exactly (``NamePrints.remove``; ``tools.name_prints_clean`` on the server,
the owner with their passkey in the app). Nothing else changes:

- the app still never **updates** a print (a print is added or taken away, never rewritten);
- the text of a name is never stored: a removal names fingerprints only, and is audited with counts only
  (``name_check.removed``);
- the wall (row-level security) is unchanged: a delete only ever sees the prints of its own workspace.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "name_prints_remove"

SQL = r"""
GRANT DELETE ON agentzaaheen.customer_name_prints TO agentzaaheen_app;
"""
