"""Migration 0081: a project's setup keeps what may not work apart from its brief (31 Dec 2026).

The scout copies two lists from the project's repository: things that are
planned, and things that are not clear to work yet. Anyone who can push writes
there, so agents read both marked untrusted, whatever a person edited. In the
brief's own text (0078) they could only be found again by their heading; here
each has a field of its own.

A setup approved before has both empty: its planned list, if any, still stands
in its brief, and ``core.runner.brief`` tells it apart there. The privileges and
walls are those of the table; only the two new columns are added to what may be
changed.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "setup_lists"

SQL = r"""
ALTER TABLE agentzaaheen.project_setups
    ADD COLUMN planned text[] NOT NULL DEFAULT '{}' CHECK (
        cardinality(planned) <= 12 AND array_position(planned, NULL) IS NULL
        AND char_length(array_to_string(planned, '')) <= 2400
    ),
    ADD COLUMN unclear text[] NOT NULL DEFAULT '{}' CHECK (
        cardinality(unclear) <= 12 AND array_position(unclear, NULL) IS NULL
        AND char_length(array_to_string(unclear, '')) <= 2400
    );
GRANT UPDATE (planned, unclear) ON agentzaaheen.project_setups TO agentzaaheen_app;
"""
