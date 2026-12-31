"""What a project's repository holds, for the scout to read (ADR-039, F17 slice 5a).

A code-hosting connector reads one repository and returns a
:class:`RepoBundle`: every file path it may show (secret files left out) and
the text of a short, fixed choice of files. All file text is written by
anyone who can push to the repository, so it is **untrusted**: it is passed
to a model only inside the untrusted tag, and never as a fact or an
instruction.

The rules here are the same for every connector (GitHub now, a local folder
through the Folder Bridge later, ADR-040):

- :func:`is_secret_path`: files that are never read or listed (keys,
  ``.env`` files, databases, backups, vendored folders).
- :func:`pick_files`: which files the scout reads, in order, within
  :data:`MAX_FILES`.
- :class:`ReadingRoom`: how much of each is kept. What the product is stands
  in its documents, so they get more room than code does.
- :func:`pick_documents`: which files say what the product is, for the
  project's knowledge (code picks them; nobody writes a list by hand).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from agentzaaheen.core.sdk.code import REPO_PATTERN
from agentzaaheen.core.sdk.docs import doc_words, is_doc
from agentzaaheen.core.sdk.site_words import is_site_file, pick_site_files, site_words

_BRANCH = r"^[A-Za-z0-9._/-]{1,255}$"  # as in RepoHealth
_PLAIN = re.compile(r"[^\x00-\x1f\x7f\\]{1,400}")

MAX_PATHS = 5000  # paths kept in a bundle; more are counted, not listed
MAX_FILES = 20  # files read
MAX_FILE_CHARS = 2000  # characters kept from one code or settings file, so several fit
MAX_DOC_CHARS = 5000  # characters kept from one document: the product often comes after the contents
MAX_DOCS_CHARS = 11000  # characters kept from all documents, so the code is always read too
# A website's own words are often the only text on the product, and what tells most (who it is for, what it
# does not do) comes last, in its questions and answers. With the documents they leave room for the code.
MAX_SITE_CHARS = 4000
MAX_PRODUCT_CHARS = 15000
MAX_TOTAL_CHARS = 18000  # characters kept from all files (about 4.5k tokens; the path list is extra)
MAX_FILE_BYTES = 200_000  # larger files are not read at all

# ADR-040: secrets are refused by default, not just hidden. Matched against the file name.
_SECRET_NAMES = (
    ".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "id_*", "*.token", "auth.json",
    "*.db", "*.sqlite", "*.sqlite3", "*.bak", "*.backup", "*.dump", "*.kdbx", "credentials*",
    ".npmrc", ".pypirc", ".netrc",
)  # fmt: skip
# ... and against every folder on the way to it.
_SECRET_FOLDERS = frozenset(
    {".git", ".ssh", ".aws", ".gnupg", "secrets", "keys", "certs", "node_modules", ".venv", "venv"}
)

# The order the scout reads in: what the project says it is (the README, then its product documents: a README
# is often only how to start the code; then its website's own words), what it is built from, files whose
# names point
# to money or measuring (where the business roles are decided), how it ships, and last the guides for people
# who change the code: they are long and say little about the product.
_ABOUT = ("README", "README.*")
_GUIDES = ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md")
_MANIFESTS = (
    "package.json", "pyproject.toml", "requirements.txt", "app.json", "app.config.*", "eas.json",
    "wrangler.toml", "wrangler.json", "wrangler.jsonc", "config.toml", "Dockerfile", "docker-compose.*",
    "go.mod", "Cargo.toml", "pubspec.yaml", "composer.json", "Gemfile", "vercel.json", "netlify.toml",
)  # fmt: skip
_SIGNALS = re.compile(
    r"stripe|paddle|revenuecat|purchases|billing|pricing|checkout|subscription|paywall"
    r"|analytics|posthog|mixpanel|amplitude|segment|sentry|plausible",
    re.IGNORECASE,
)
_CODE_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx", ".py", ".swift", ".kt", ".dart", ".go", ".rb"})
_MANIFEST_DEPTH = 2  # a manifest counts up to two folders down (apps/web/package.json)
_FIRST_MANIFESTS = 3  # read before the rest, so a project of many packages leaves room for its other files
_MAX_WORKFLOWS = 4
_MAX_SIGNALS = 6
_MAX_PRODUCT_DOCS = 3  # product documents read besides the README

MAX_DOCUMENTS = 12  # product documents picked for a project's knowledge
# Files whose names say they describe the product, wherever they are.
_PRODUCT_DOC = re.compile(
    r"(?:^|[^a-z])(?:brd|prd|product|overview|about|features?|pricing|faq|guide|vision|brief)(?:[^a-z]|$)",
    re.IGNORECASE,
)
# A website's own pages: what the customers read.
_SITE_PAGES = re.compile(r"(?:^|/)(?:src/)?(?:pages|content)/", re.IGNORECASE)
# The pages that say most about a product, in the order they are picked.
_KEY_PAGES = (
    "index",
    "home",
    "products",
    "product",
    "features",
    "pricing",
    "about",
    "about-us",
    "faq",
    "docs",
)
# Pages that say nothing about the product: errors, signing in, paying, legal notices, templates ([slug]).
_EMPTY_PAGE = re.compile(
    r"^(?:\d{3}|.*(?:sign-?(?:in|up|out)|log-?(?:in|out)|register|account|password|checkout|thank-?you|cookie"
    r"|disclosure|disclaimer|imprint|unsubscribe|callback).*|.*\[.*)$",
    re.IGNORECASE,
)
_LANGUAGE_FOLDER = re.compile(
    r"(?:^|/)(?:[a-z]{2}(?:-[a-z]{2})?|\[[^/]*\])(?:/|$)", re.IGNORECASE
)  # a translated copy
_BLOG = re.compile(r"(?:^|/)(?:blogs?|posts?|news|articles?)(?:/|$)", re.IGNORECASE)
# Working notes, never customer-facing: a folder with one of these words is not looked in, and a document
# outside the website's pages is not picked by such a name (a public "security" page is for customers).
_INTERNAL_DOC = re.compile(
    r"(?:^|[^a-z])(?:hand-?offs?|internal|security|threat|incidents?|archive|changelog|contributing|licen[cs]e"
    r"|todo|adr|decisions?|runbooks?|tests?|fixtures?|templates?|vendor|third[-_ ]?party"
    r"|code[-_ ]of[-_ ]conduct|audits?|plans?|rules|skills?|layouts?|components?|crates"
    r"|packages)(?:[^a-z]|$)",
    re.IGNORECASE,
)


def is_plain_path(path: str) -> bool:
    """A path as code hosts give it: forward slashes, no ``..`` part, no leading slash, no control codes."""
    if not _PLAIN.fullmatch(path) or path.startswith("/"):
        return False
    return all(part not in {"", ".", ".."} for part in path.split("/"))


def _plain(path: str) -> str:
    if not is_plain_path(path):
        raise ValueError("a file path must be plain: no '..', no leading slash, no control characters")
    return path


PlainPath = Annotated[str, AfterValidator(_plain)]


class _Shape(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RepoFile(_Shape):
    """One file the scout reads. ``text`` is untrusted; ``cut`` says the end was left off."""

    path: PlainPath
    text: str = Field(max_length=MAX_DOC_CHARS)
    cut: bool


class RepoBundle(_Shape):
    """One repository as the scout sees it: its paths, and the text of the files it picked.

    ``paths`` leaves out secret files (``secret_files`` counts them) and stops at
    :data:`MAX_PATHS` (``total_files`` counts every file that is not secret).
    """

    repo: str = Field(pattern=REPO_PATTERN)
    branch: str = Field(pattern=_BRANCH)
    paths: tuple[str, ...] = Field(max_length=MAX_PATHS)
    total_files: int = Field(ge=0)
    secret_files: int = Field(ge=0)
    files: tuple[RepoFile, ...] = Field(max_length=MAX_FILES)
    read_at: AwareDatetime

    @model_validator(mode="after")
    def _consistent(self) -> RepoBundle:
        listed = set(self.paths)
        if len(listed) != len(self.paths):
            raise ValueError("a path is listed twice")
        if self.total_files < len(self.paths):
            raise ValueError("total_files counts fewer files than are listed")
        if any(f.path not in listed for f in self.files):
            raise ValueError("a file was read that is not in the list")
        if any(is_secret_path(p) for p in self.paths):
            raise ValueError("a secret file is listed")
        if sum(len(f.text) for f in self.files) > MAX_TOTAL_CHARS:
            raise ValueError("the files hold more text than the scout may read")
        return self

    def missing(self, cited: Iterable[str]) -> tuple[str, ...]:
        """The cited paths that are not in this repository (for checking a model's answer)."""
        listed = set(self.paths)
        return tuple(p for p in cited if p not in listed)


class ReadingRoom:
    """How much of each file the scout keeps: a cap per file, per kind (document or code) and in all."""

    def __init__(self) -> None:
        self._room = MAX_TOTAL_CHARS
        self._docs = MAX_DOCS_CHARS
        self._product = MAX_PRODUCT_CHARS

    def left(self, path: str) -> int:
        """Characters the file at ``path`` may still take; ``0``: do not read it."""
        if _is_text_doc(path):
            return min(MAX_DOC_CHARS, self._docs, self._product, self._room)
        if is_site_file(path):
            return min(MAX_SITE_CHARS, self._product, self._room)
        return min(MAX_FILE_CHARS, self._room)

    def take(self, path: str, text: str) -> RepoFile:
        """The start of the file, as much as there is room for (a website page: its words only)."""
        words = site_words(text) if is_site_file(path) else doc_words(path, text)
        keep = self.left(path)
        kept = words[:keep]
        self._room -= len(kept)
        if _is_text_doc(path):
            self._docs -= len(kept)
        if _is_text_doc(path) or is_site_file(path):
            self._product -= len(kept)
        return RepoFile(path=path, text=kept, cut=len(words) > keep)


def _is_text_doc(path: str) -> bool:
    return is_doc(path) or _named(path, _ABOUT)


def is_secret_path(path: str) -> bool:
    """True if the file is never read or listed: a key, an ``.env`` file, a database, a vendored folder."""
    parts = PurePosixPath(path).parts
    if any(part.lower() in _SECRET_FOLDERS for part in parts[:-1]):
        return True
    name = parts[-1].lower() if parts else ""
    return any(fnmatchcase(name, pattern) for pattern in _SECRET_NAMES)


def pick_files(paths: Sequence[str]) -> list[str]:
    """The files the scout reads, in reading order, at most :data:`MAX_FILES` (secret files never)."""
    usable = [p for p in paths if is_plain_path(p) and not is_secret_path(p)]
    by_depth = sorted(usable, key=lambda p: (p.count("/"), p.lower()))
    picked: list[str] = []

    def take(found: Iterable[str], limit: int = MAX_FILES) -> None:
        for path in list(found)[:limit]:
            if path not in picked and len(picked) < MAX_FILES:
                picked.append(path)

    take(p for p in by_depth if p.count("/") == 0 and _named(p, _ABOUT))
    take((p for p in pick_documents(paths) if p not in picked), _MAX_PRODUCT_DOCS)
    take(pick_site_files(usable))  # often the only place a product says what it is
    manifests = [p for p in by_depth if p.count("/") <= _MANIFEST_DEPTH and _named(p, _MANIFESTS)]
    take(manifests, _FIRST_MANIFESTS)
    take(
        (p for p in by_depth if PurePosixPath(p).suffix in _CODE_SUFFIXES and _SIGNALS.search(p)),
        _MAX_SIGNALS,
    )
    take(
        (p for p in by_depth if p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml"))),
        _MAX_WORKFLOWS,
    )
    take(manifests)
    take(p for p in by_depth if p.count("/") == 0 and _named(p, _GUIDES))
    return picked


def pick_documents(paths: Sequence[str]) -> tuple[str, ...]:
    """The files that say what the product is, most telling first, at most :data:`MAX_DOCUMENTS`.

    The main README, then documents named for the product (a brief, pricing, an FAQ), then the
    website's own pages, the home page first. Secret files, working notes (handoffs, security,
    decisions), translated copies, blog posts and pages such as sign-in or "not found" never.
    """
    usable = [
        p for p in paths
        if is_plain_path(p) and is_doc(p) and not is_secret_path(p)
        and not _INTERNAL_DOC.search(p.rpartition("/")[0])
    ]  # fmt: skip
    by_depth = sorted(usable, key=lambda p: (p.count("/"), p.lower()))
    readme = [p for p in by_depth if p.count("/") == 0 and _named(p.upper(), ("README.*",))]
    product = [
        p for p in by_depth
        if not _SITE_PAGES.search(p) and _PRODUCT_DOC.search(PurePosixPath(p).stem)
        and not _INTERNAL_DOC.search(PurePosixPath(p).stem)
    ]  # fmt: skip
    pages = sorted((p for p in by_depth if _is_telling_page(p)), key=_page_order)  # stable: depth, then name
    return tuple(dict.fromkeys([*readme, *product, *pages]))[:MAX_DOCUMENTS]


def _is_telling_page(path: str) -> bool:
    folder, _, _ = path.rpartition("/")
    return (
        _SITE_PAGES.search(path) is not None
        and _LANGUAGE_FOLDER.search(folder) is None
        and _BLOG.search(folder) is None
        and _EMPTY_PAGE.match(PurePosixPath(path).stem) is None
    )


def _page_order(path: str) -> int:
    """The website's own top pages first, in :data:`_KEY_PAGES` order; every other page after them."""
    stem = PurePosixPath(path).stem.lower()
    top = path.rpartition("/")[0].lower().endswith(("pages", "content"))
    return _KEY_PAGES.index(stem) if top and stem in _KEY_PAGES else len(_KEY_PAGES)


def _named(path: str, patterns: Sequence[str]) -> bool:
    name = PurePosixPath(path).name
    return any(fnmatchcase(name, pattern) for pattern in patterns)
