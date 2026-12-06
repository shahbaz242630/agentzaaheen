"""Migration 0043: which model answered a model host's last test (ADR-046 slice 3).

The Test (and its daily re-test) sends one tiny completion and reads the
answer's ``model`` field: the name the host itself gives the model that
answered. Kept beside the other test findings as ``answered_model``, so the
next day's test can tell when a host has quietly swapped its model (the
``model_host_test_drifted`` warning). It is the host's own words, so it is
checked like ``upstream_model`` (1 to 200 characters, no control
characters), never put in an id column, and never logged.

The app may write it with the other test findings; nothing else changes.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "model_host_answered"

SQL = r"""
ALTER TABLE agentzaaheen.model_hosts
    ADD COLUMN answered_model text
        CHECK (char_length(answered_model) BETWEEN 1 AND 200 AND answered_model !~ '[[:cntrl:]]');

GRANT UPDATE (answered_model) ON agentzaaheen.model_hosts TO agentzaaheen_app;
"""
