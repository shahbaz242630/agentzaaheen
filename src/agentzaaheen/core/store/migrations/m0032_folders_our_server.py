"""Migration 0032: a folder may be set to Our server; passages that left are recorded (F18 slice 3a).

ADR-040 and ADR-SEC-012 (amended 4 Dec 2026). With **Our server**, the
laptop's chat may send a few short passages of a folder's matching files
with a question to **our own server's model** (through the tunnel, as every
chat question goes). Nothing about the folder is kept on the server.

- ``local_folders.setting`` now allows ``our_server``. *Cloud* is still refused
  by the database until its own slice.
- ``left_laptop.kind`` now allows ``passage``: every passage that left is one
  append-only row (which folder, where to, why, who allowed it, the scan result),
  never the passage itself, a file name or a path.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "folders_our_server"

SQL = r"""
ALTER TABLE agentzaaheen.local_folders DROP CONSTRAINT local_folders_setting_check;
ALTER TABLE agentzaaheen.local_folders ADD CONSTRAINT local_folders_setting_check
    CHECK (setting IN ('off', 'local_only', 'our_server'));

ALTER TABLE agentzaaheen.left_laptop DROP CONSTRAINT left_laptop_kind_check;
ALTER TABLE agentzaaheen.left_laptop ADD CONSTRAINT left_laptop_kind_check
    CHECK (kind IN ('folder_status', 'summary', 'passage'));
"""
