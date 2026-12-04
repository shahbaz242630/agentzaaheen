"""Names the Folder Bridge never reads: secrets, keys, private data (ADR-040, ADR-SEC-012).

A hard refusal, not just hidden. Names are matched ignoring case, on the **long**
name inside the folder (after ``realpath``, so an 8.3 short name such as
``NODE_M~1`` is judged as ``node_modules``). Every part of the path counts: a file
inside ``.ssh/`` is blocked whatever its own name.

The Chairman's own list comes on top. He may unblock **one file at a time**
(with Windows Hello, in slice 1b): that lifts only the file's own name rule,
never a blocked folder above it, and never the content secret scan.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field

# Folders whose whole contents are blocked (a part anywhere in the path).
BLOCKED_FOLDERS = frozenset(
    {
        ".git",
        ".ssh",
        ".aws",
        ".gnupg",
        ".docker",
        ".kube",
        ".azure",
        "secrets",
        "keys",
        "certs",
        "node_modules",
    }
)
# Parts that are blocked only when they follow each other (``.config/gcloud``).
BLOCKED_PAIRS = frozenset({(".config", "gcloud")})
# Name patterns (shell-style, lower case) blocked wherever they appear.
BLOCKED_NAMES: tuple[str, ...] = (
    ".env*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_*",
    "*.token",
    "auth.json",
    "*.kdbx",
    "*.ppk",
    "*.jks",
    "*.keystore",
    "*.ovpn",
    "*.rdp",
    "credentials*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
    "*.sqlite*",
    "*.db",
    "*.mdb",
    "*.accdb",
    "*.bak",
    "*.backup",
    "*.dump",
    "*.pst",
    "*.ost",
    "wallet*",
    "thumbs.db",
    "desktop.ini",
)
_PATTERN = re.compile(r"^[a-z0-9 ._*?\-]{1,64}$")


def own_patterns(patterns: Iterable[str]) -> tuple[str, ...]:
    """The Chairman's own name patterns, checked: lower case letters, digits, ``. _ - *  ?`` and spaces."""
    kept = []
    for pattern in patterns:
        lowered = pattern.strip().lower()
        if not _PATTERN.match(lowered) or set(lowered) <= {"*", "?", "."}:
            raise ValueError("a pattern names files, such as *.csv or private*, never everything")
        kept.append(lowered)
    return tuple(kept)


def _name_blocked(part: str, patterns: Collection[str]) -> bool:
    lowered = part.lower()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in patterns)


@dataclass(frozen=True)
class DenyList:
    """The names blocked in one folder: the defaults, the Chairman's own, minus files he unblocked.

    ``unblocked`` holds long names inside the folder (``a/b.txt``), compared ignoring case.
    """

    own: tuple[str, ...] = ()
    unblocked: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        object.__setattr__(self, "own", own_patterns(self.own))
        object.__setattr__(self, "unblocked", frozenset(u.lower() for u in self.unblocked))

    def blocked(self, relative: str) -> bool:
        """Whether the long name ``relative`` (parts joined with ``/``) is blocked."""
        parts = [p for p in relative.replace("\\", "/").split("/") if p]
        if not parts:
            return False  # the folder itself
        patterns = (*BLOCKED_NAMES, *self.own)
        lowered = [p.lower() for p in parts]
        for index, part in enumerate(lowered[:-1]):  # the folders above it: never unblocked
            if part in BLOCKED_FOLDERS or _name_blocked(part, patterns):
                return True
            if (part, lowered[index + 1]) in BLOCKED_PAIRS:
                return True
        last = lowered[-1]
        if last not in BLOCKED_FOLDERS and not _name_blocked(last, patterns):
            return False
        return "/".join(lowered) not in self.unblocked
