"""Migration 0027: each passage's meaning, for meaning search (ADR-037, F12 slice 3).

Word search finds a passage only when it shares words with the question (the
Board's test set: 12 of 25). Each passage in ``knowledge_pieces`` (a project's
product documents) and ``company_pieces`` (our own documents, the Board's
only) may now also hold its **meaning**: 768 numbers from the embedding model
on our own server (pgvector's ``vector``), and the name of the model that made
them. Passages whose meaning points the same way as a question's mean much
the same thing, whatever their words (25 questions: 19 found).

A meaning and its model's name come together or not at all (a passage read
while the model could not be reached has neither, and is read again later).
Nothing else changes: the walls, the readers and who may write stay as they
were (rows are still only added and deleted, never updated). Search compares
only meanings made by the model asked, so a new model never mixes with an old
one.

pgvector is part of our database image, but adding an extension needs the
database's admin, so ``tools.laptop_db`` (laptop and server) and the test
set-up add it before the migrations run; this migration refuses to run
without it, saying so, rather than half-applying.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "knowledge_meaning"

SQL = r"""
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_extension WHERE extname = 'vector') THEN
        RAISE EXCEPTION 'pgvector is not installed in this database: its admin adds it first (tools.laptop_db does)'
            USING ERRCODE = 'feature_not_supported';
    END IF;
END
$$;

ALTER TABLE agentzaaheen.knowledge_pieces
    ADD COLUMN meaning public.vector(768),
    ADD COLUMN meaning_by text CHECK (meaning_by ~ '^[a-z0-9][a-z0-9.-]{0,63}$'),
    ADD CONSTRAINT knowledge_pieces_meaning_pair CHECK ((meaning IS NULL) = (meaning_by IS NULL));

ALTER TABLE agentzaaheen.company_pieces
    ADD COLUMN meaning public.vector(768),
    ADD COLUMN meaning_by text CHECK (meaning_by ~ '^[a-z0-9][a-z0-9.-]{0,63}$'),
    ADD CONSTRAINT company_pieces_meaning_pair CHECK ((meaning IS NULL) = (meaning_by IS NULL));
"""
