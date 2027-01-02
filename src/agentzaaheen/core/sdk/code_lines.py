"""The lines of a proposed change with their numbers, and which changed files are tests (2 Jan 2027).

A code host gives a change as a patch: only its ``@@`` heads hold numbers, so a small model asked for "the
file and the line" left the line out or counted wrongly. Code counts instead (:func:`numbered`). Whether a
test file is among the changed files is said the same way, by path (:func:`which_tests`).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

NUMBERS_SAY = (
    "In each change below, the number before a line is its line number in the new file; a line that starts "
    "with - was taken out."
)
TESTS_SAY = "Test files among the changed files:"
MAX_TESTS_NAMED = 5
_HEAD = re.compile(r"@@ -\d{1,9}(?:,(\d{1,9}))? \+(\d{1,9})(?:,(\d{1,9}))? @@")
_TEST_FOLDERS = frozenset({"test", "tests", "__tests__", "e2e", "spec", "specs"})
_TEST_NAME = re.compile(r"test_[^/]*|[^/]*(?:[._-](?:test|spec)|(?-i:Tests?))\.[a-z]{1,6}", re.IGNORECASE)
_CODE = frozenset(
    {"c", "cc", "cpp", "cs", "dart", "ex", "go", "java", "js", "jsx", "kt", "kts", "m", "mjs", "mm", "php"}
    | {"py", "rb", "rs", "scala", "sh", "sql", "svelte", "swift", "ts", "tsx", "vue"}
)


def numbered(patch: str, room: int) -> tuple[str, bool]:
    """``patch`` with each line's number in the new file before it, at most ``room`` characters, and if cut.

    Only whole lines are kept. A line before the first ``@@`` head has no known number and gets none.
    """
    shown: list[str] = []
    used = at = old = new = 0
    for line in patch.split("\n"):
        text = line
        if old <= 0 and new <= 0:  # the last part's lines are all counted: only now can a head follow
            head = _HEAD.match(line)
            if head is not None:
                old, at, new = int(head[1] or 1), int(head[2]), int(head[3] or 1)
        elif line.startswith("-"):
            old -= 1
        elif not line.startswith("\\"):  # "\ No newline at end of file" is no line of the file
            text, at, new = f"{at} {line}", at + 1, new - 1
            old -= 0 if line.startswith("+") else 1
        if used + len(text) > room:
            return "\n".join(shown) or text[:room], True
        shown.append(text)
        used += len(text) + 1
    return "\n".join(shown), False


def is_test_file(path: str) -> bool:
    """Whether ``path`` is a test by its folder or its name, in the usual ways of writing one."""
    *folders, name = path.split("/")
    return is_code_file(name) and (
        any(folder.lower() in _TEST_FOLDERS for folder in folders) or _TEST_NAME.fullmatch(name) is not None
    )


def is_code_file(path: str) -> bool:
    """Whether ``path`` is program code by its ending (not settings, a lock file, words or a picture)."""
    return path.rpartition(".")[2].lower() in _CODE and "." in path


def which_tests(paths: Sequence[str], changed: int) -> str:
    """Which of the changed files are tests. ``changed``: how many changed, listed or not."""
    tests = [path for path in paths if is_test_file(path)]
    if tests:
        more = len(tests) - MAX_TESTS_NAMED
        others = f" and {more} more" if more > 0 else ""
        return f"{TESTS_SAY} {', '.join(tests[:MAX_TESTS_NAMED])}{others}"
    among = f" of the {len(paths)} listed" if changed > len(paths) else ""
    return f"{TESTS_SAY} none{among} (tests that were in the project before are not shown here)"
