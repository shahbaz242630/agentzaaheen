"""Each project's brief on this laptop: what it is, in our own words, for its model agents to read first.

``--briefs DIR`` names a local folder (``projects/briefs/``, git-ignored like
the other project lists) holding one plain-text file per project, named by its
workspace: ``zaaheen.md``, ``sandoq-kin.md``. An agent asked to work a task in
a workspace gets that workspace's file and no other (the ask looks it up by the
workspace it was asked in); the Board has none.

A brief is read when an agent is asked and only again when the file changed
(its size or time changed): the Chairman can correct a brief while the
dashboard runs and the next task uses it, with no restart, and an unchanged
file is not read again. It is cleaned and capped by the core
(:mod:`agentzaaheen.core.runner.brief`); here a file longer than
:data:`~agentzaaheen.core.runner.brief.MAX_BRIEF_CHARS` is cut and said so, a
file that is not text or holds anything that looks like a key, token or
password is not used, and a workspace with no file works as before.

Each of these is logged once, when it first happens or the file changes: never
once per run, and never the brief's words (only its workspace and length).
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from agentzaaheen.core.runner.brief import MAX_BRIEF_CHARS, clean_brief
from agentzaaheen.core.sdk import contains_secret, get_logger, say

MAX_BYTES = 64 * 1024  # read no more of a file than this: a brief is a few hundred words
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")  # a workspace's slug: never a path
_UNSEEN = (-1, -1)  # the "size and time" of a file that could not even be looked at


class ProjectBriefs:
    """The briefs folder: one workspace's brief at a time, read again only when its file changed."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._read: dict[str, tuple[tuple[int, int], str]] = {}  # slug -> (size and time, brief)
        self._missing: set[str] = set()  # workspaces already said to have none
        self._log = get_logger("agentzaaheen.briefs")

    def __call__(self, slug: str) -> str:
        """``slug``'s brief, cleaned and capped; "" when it has none or it cannot be used."""
        if _SLUG.fullmatch(slug) is None:
            return ""
        path = self._folder / f"{slug}.md"
        try:
            found: os.stat_result | None = path.stat()
        except FileNotFoundError:
            return self._none(slug)
        except OSError:
            found = None  # there, but it cannot even be looked at
        self._missing.discard(slug)
        stamp = _UNSEEN if found is None else (found.st_size, found.st_mtime_ns)
        known = self._read.get(slug)
        if known is not None and known[0] == stamp:  # unchanged (or already said to be unusable)
            return known[1]
        if found is None:
            return self._refused(slug, stamp, "brief.unreadable")
        if not stat.S_ISREG(found.st_mode):
            return self._refused(slug, stamp, "brief.not_a_file")
        return self._load(slug, path, stamp)

    def _none(self, slug: str) -> str:
        """No brief: said once for the workspace (again only if one comes and goes)."""
        self._read.pop(slug, None)
        if slug not in self._missing:
            self._missing.add(slug)
            say(self._log, "project_brief_missing", workspace=slug)
        return ""

    def _load(self, slug: str, path: Path, stamp: tuple[int, int]) -> str:
        try:
            with path.open("rb") as file:
                data = file.read(MAX_BYTES + 1)
        except OSError:
            return self._refused(slug, stamp, "brief.unreadable")
        try:
            # A file cut at MAX_BYTES may end inside a character: only that one is dropped.
            errors = "ignore" if len(data) > MAX_BYTES else "strict"
            text = data[:MAX_BYTES].decode("utf-8-sig", errors=errors)
        except UnicodeDecodeError:
            return self._refused(slug, stamp, "brief.not_text")
        if contains_secret(text):
            return self._refused(slug, stamp, "brief.holds_secret")
        brief = clean_brief(text)
        if len(data) > MAX_BYTES or len(brief) > MAX_BRIEF_CHARS:
            say(self._log, "project_brief_trimmed", workspace=slug, chars=len(brief))
            brief = brief[:MAX_BRIEF_CHARS].strip()
        self._read[slug] = (stamp, brief)
        say(self._log, "project_brief_loaded", workspace=slug, chars=len(brief))
        return brief

    def _refused(self, slug: str, stamp: tuple[int, int], code: str) -> str:
        """Not used, and said so once: until the file changes (or can be looked at again)."""
        self._read[slug] = (stamp, "")
        say(self._log, "project_brief_unusable", workspace=slug, code=code)
        return ""


def project_briefs(folder: Path | None) -> ProjectBriefs | None:
    """The briefs in ``folder`` (``--briefs``), saying what was found; ``None`` without one."""
    if folder is None:
        return None
    if not folder.is_dir():
        print(f"dashboard: no project briefs folder at {folder}, so agents work without briefs.")
        return None
    names = sorted(p.stem for p in folder.glob("*.md") if _SLUG.fullmatch(p.stem))
    print(f"dashboard: project briefs for {', '.join(names) or 'no project yet'} ({folder.name}).")
    return ProjectBriefs(folder)
