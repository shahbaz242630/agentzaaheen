"""A change's lines carry their numbers in the new file, and code says which changed files are tests."""

from __future__ import annotations

import time

import pytest

from agentzaaheen.core.sdk.code_lines import is_code_file, is_test_file, numbered, which_tests

PATCH = (
    "@@ -10,3 +10,4 @@ class Plan\n export function keep(id: string) {\n-  store.set('a', id)\n"
    "+  store.set('b', id)\n+  log(id)\n }\n\\ No newline at end of file\n@@ -40 +41 @@\n-x\n+y"
)


def test_each_line_of_the_new_file_has_its_number_and_a_removed_one_has_none() -> None:
    text, cut = numbered(PATCH, 6_000)
    assert not cut
    assert text.splitlines() == [
        "@@ -10,3 +10,4 @@ class Plan",
        "10  export function keep(id: string) {",
        "-  store.set('a', id)",
        "11 +  store.set('b', id)",
        "12 +  log(id)",
        "13  }",
        "\\ No newline at end of file",
        "@@ -40 +41 @@",
        "-x",
        "41 +y",
    ]


def test_lines_before_any_place_is_known_get_no_number() -> None:
    assert numbered("+a\n-b", 100) == ("+a\n-b", False)


def test_a_code_line_that_looks_like_a_head_is_still_counted() -> None:
    text, _ = numbered("@@ -1,2 +1,3 @@\n a\n+@@ -9 +9 @@\n b", 100)
    assert text.splitlines()[1:] == ["1  a", "2 +@@ -9 +9 @@", "3  b"]


def test_the_numbers_never_make_a_change_longer_than_its_room_and_a_cut_is_said() -> None:
    patch = "@@ -0,0 +1,900 @@\n" + "\n".join("+x" for _ in range(900))
    text, cut = numbered(patch, 1_000)
    assert cut
    assert len(text) <= 1_000
    assert text.splitlines()[-1].endswith("+x")  # a whole line, never half a number
    long, cut = numbered("+" + "x" * 500, 100)
    assert (len(long), cut) == (100, True)


@pytest.mark.parametrize(
    "path",
    ["tests/a.py", "src/__tests__/a.tsx", "test_pay.py", "pkg/pay_test.go", "src/pay.test.ts", "e2e/login.ts",
     "app/src/test/java/PayTest.java", "Tests/PayTests.swift", "src/pay.spec.js", "spec/pay_spec.rb"],
)  # fmt: skip
def test_a_test_file_is_known_by_its_path(path: str) -> None:
    assert is_test_file(path)


@pytest.mark.parametrize(
    "path",
    ["src/latest.ts", "src/contest/a.py", "docs/testing.md", "src/attest.go", "src/special.ts", "a.py"],
)
def test_other_files_are_not(path: str) -> None:
    assert not is_test_file(path)


def test_code_is_told_from_settings_and_lock_files() -> None:
    assert is_code_file("src/pay.ts")
    assert not any(map(is_code_file, ("package.json", "README.md", "uv.lock", "logo.png", "Makefile")))


def test_the_line_on_tests_names_them_or_says_there_are_none_among_those_listed() -> None:
    assert (
        which_tests(["src/a.ts", "tests/a.test.ts"], 2)
        == "Test files among the changed files: tests/a.test.ts"
    )
    assert which_tests(["src/a.ts"], 1).startswith("Test files among the changed files: none (")
    assert "none of the 1 listed" in which_tests(["src/a.ts"], 80)
    many = which_tests([f"tests/a{n}.py" for n in range(9)], 9)
    assert many.endswith("tests/a4.py and 4 more")


def test_odd_text_is_fast() -> None:
    began = time.perf_counter()
    for text in ("@@ -1 +1 @@\n" + "+\n" * 10_000, "@@ " * 7_000, "@@ -" + "1" * 20_000, "/" * 20_000):
        numbered(text, 24_000)
        is_test_file(text)
    assert time.perf_counter() - began < 0.3


def test_the_remark_on_a_missing_last_line_break_is_no_line_of_the_file() -> None:
    remark = "\\ No newline at end of file"
    patch = f"@@ -3,1 +3,1 @@\n-old\n{remark}\n+new\n{remark}"
    assert numbered(patch, 500) == (f"@@ -3,1 +3,1 @@\n-old\n{remark}\n3 +new\n{remark}", False)
