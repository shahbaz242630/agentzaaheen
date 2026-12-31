"""What the scout may read from a repository: secret files never, a short fixed choice of the rest."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from agentzaaheen.core.sdk import (
    MAX_FILE_CHARS,
    MAX_TOTAL_CHARS,
    ReadingRoom,
    RepoBundle,
    RepoFile,
    is_secret_path,
    pick_documents,
    pick_files,
)
from agentzaaheen.core.sdk.repo_files import (
    MAX_DOC_CHARS,
    MAX_DOCS_CHARS,
    MAX_DOCUMENTS,
    MAX_PRODUCT_CHARS,
    MAX_SITE_CHARS,
)

NOW = datetime(2026, 10, 24, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "path",
    [
        ".env", ".env.production", "apps/api/.env.local", "prod.env", "certs/site.pem", "deploy/server.key",
        "id_ed25519", "ios/cert.p12", "a/b/token.pfx", "github.token", "auth.json", "data/app.db",
        "local.sqlite3", "dump.bak", "db.backup", "pg.dump", "Vault.kdbx", "credentials.json", ".npmrc",
        ".git/config", "x/.ssh/known_hosts", ".aws/config", "secrets/anything.txt", "Keys/readme.md",
        "node_modules/react/index.js", "web/node_modules/a.js", ".venv/lib/x.py", ".ENV",
    ],
)  # fmt: skip
def test_secret_files_are_refused(path: str) -> None:
    assert is_secret_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "src/env.ts",
        "docs/keys-and-locks.md",
        "package.json",
        "environment.md",
        "src/keyboard.tsx",
    ],
)
def test_ordinary_files_are_not_secret(path: str) -> None:
    assert not is_secret_path(path)


def test_the_scout_reads_the_readme_manifests_money_workflows_and_the_guides_last() -> None:
    paths = [
        "src/lib/stripe.ts", "README.md", ".github/workflows/ci.yml", "apps/web/package.json",
        "docs/deep/a/package.json", "AGENTS.md", "src/analytics/posthog.ts", "src/pricing.png", ".env",
        "src/app.tsx", "package.json", "docs/README.md",
    ]  # fmt: skip
    assert pick_files(paths) == [
        "README.md",
        "package.json",
        "apps/web/package.json",
        "src/analytics/posthog.ts",
        "src/lib/stripe.ts",
        ".github/workflows/ci.yml",
        "AGENTS.md",
    ]


def test_a_project_of_many_packages_leaves_room_for_its_other_files() -> None:
    packages = [f"packages/p{i}/package.json" for i in range(6)]
    picked = pick_files(["README.md", *packages, "src/billing.ts", ".github/workflows/ci.yml"])
    assert picked == [
        "README.md", *packages[:3], "src/billing.ts", ".github/workflows/ci.yml", *packages[3:],
    ]  # fmt: skip


def test_at_most_twenty_files_and_never_a_secret() -> None:
    paths = [f"src/billing/f{i:02}.ts" for i in range(30)] + [f".github/workflows/w{i}.yml" for i in range(9)]
    paths += ["secrets/stripe.ts", "README.md", "..", "../stripe.ts"]
    picked = pick_files(paths)
    assert len(picked) == 11  # README, 4 workflows, 6 money files
    assert picked[0] == "README.md"
    assert not [p for p in picked if is_secret_path(p) or ".." in p]


def _bundle(**change: object) -> RepoBundle:
    fields: dict[str, object] = {
        "repo": "o/r",
        "branch": "main",
        "paths": ("README.md", "src/a.ts"),
        "total_files": 2,
        "secret_files": 1,
        "files": (RepoFile(path="README.md", text="# R", cut=False),),
        "read_at": NOW,
    }
    return RepoBundle.model_validate(fields | change)


def test_a_bundle_says_which_cited_paths_do_not_exist() -> None:
    assert _bundle().missing(["src/a.ts", "apps/agentzaaheen/plugins/x.py", "README.md"]) == (
        "apps/agentzaaheen/plugins/x.py",
    )


@pytest.mark.parametrize(
    "change",
    [
        {"paths": ("README.md", "README.md")},
        {"total_files": 1},
        {"files": (RepoFile(path="other.md", text="", cut=False),)},
        {"paths": ("README.md", ".env"), "total_files": 2},
        {"files": tuple(RepoFile(path="README.md", text="x" * MAX_FILE_CHARS, cut=True) for _ in range(10))},
        {"files": (RepoFile.model_construct(path="README.md", text="x" * (MAX_TOTAL_CHARS + 1), cut=False),)},
        {"read_at": datetime(2026, 10, 24, 9, 0)},  # noqa: DTZ001  # a naive time on purpose
    ],
)
def test_a_bundle_that_breaks_a_rule_is_refused(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _bundle(**change)


@pytest.mark.parametrize("path", ["/etc/passwd", "a/../b", "..", "a\\b", "a\x00b"])
def test_a_file_path_must_be_plain(path: str) -> None:
    with pytest.raises(ValidationError):
        RepoFile(path=path, text="", cut=False)


# ---- the product documents code picks for a project's knowledge


def test_the_product_documents_are_picked_most_telling_first() -> None:
    paths = [
        "src/app.ts", "site/src/pages/security.astro", "docs/pricing.md", "Shop_BRD_v1.0.md", "README.md",
        "site/src/pages/index.astro", "docs/notes.md",
    ]  # fmt: skip
    assert pick_documents(paths) == (
        "README.md", "Shop_BRD_v1.0.md", "docs/pricing.md",
        "site/src/pages/index.astro", "site/src/pages/security.astro",
    )  # fmt: skip


@pytest.mark.parametrize(
    "path",
    [
        "docs/handoffs/product.md", "docs/internal/overview.md", "docs/security-guide.md", "CHANGELOG.md",
        "requirements.txt", "secrets/product.md", "node_modules/x/README.md", "../product.md",
        "tests/pages/index.md", "docs/product.pdf",
    ],
)  # fmt: skip
def test_working_notes_secrets_and_other_files_are_never_picked(path: str) -> None:
    assert pick_documents([path]) == ()


def test_only_so_many_documents_are_picked() -> None:
    assert len(pick_documents([f"docs/guide-{i}.md" for i in range(40)])) == MAX_DOCUMENTS


def test_a_websites_home_page_comes_first_and_empty_or_copied_pages_are_left_out() -> None:
    pages = "site/src/pages/"
    telling = [
        f"{pages}index.astro",
        f"{pages}products.astro",
        f"{pages}pricing.astro",
        f"{pages}company.astro",
    ]
    left_out = [
        f"{pages}de/pricing.astro", f"{pages}[lang]/about.astro", f"{pages}[slug].astro", f"{pages}404.astro",
        f"{pages}checkout.astro", "site/account/pages/sign-in.astro", "site/account/pages/account.astro",
        "site/account/pages/sso-callback.astro",
        "site/src/layouts/Guide.astro", "src/components/Faq.astro", "src/content/blog/a-complete-guide.md",
        "docs/audits/brd-coverage.md", "docs/plans/product.md", "My skills folder/platform-guide.md",
    ]  # fmt: skip
    assert pick_documents([*left_out, *reversed(telling)]) == tuple(telling)


# ---- what the scout reads first, and how much of it


def test_the_scout_reads_the_product_documents_right_after_the_readme() -> None:
    paths = [
        "package.json", "Shop_BRD_v1.0.md", "README.md", "docs/pricing.md", "docs/faq.md", "docs/vision.md",
        "docs/handoffs/product.md", "secrets/product.md", "src/billing.ts",
    ]  # fmt: skip
    assert pick_files(paths) == [
        "README.md", "Shop_BRD_v1.0.md", "docs/faq.md", "docs/pricing.md", "package.json", "src/billing.ts",
    ]  # fmt: skip


def test_documents_get_more_room_than_code_but_never_all_of_it() -> None:
    room = ReadingRoom()
    long = "w" * 50_000
    kept = [room.take(p, long) for p in ("README.md", "brief.md", "faq.md")]
    assert [len(f.text) for f in kept] == [MAX_DOC_CHARS, MAX_DOC_CHARS, MAX_DOCS_CHARS - 2 * MAX_DOC_CHARS]
    assert all(f.cut for f in kept)
    assert room.left("vision.md") == 0
    code = []
    while room.left("src/a.ts") > 0:
        code.append(room.take("src/a.ts", long))
    assert len(code[0].text) == MAX_FILE_CHARS
    assert sum(len(f.text) for f in [*kept, *code]) == MAX_TOTAL_CHARS


def test_a_website_page_is_read_as_words_not_code() -> None:
    page = "---\nimport Hero from './Hero.astro';\n---\n<h1>Meal plans</h1>\n<p>For busy families.</p>"
    kept = ReadingRoom().take("site/src/pages/index.astro", page)
    assert kept.text == "# Meal plans\n\nFor busy families."
    assert not kept.cut


def test_a_websites_own_words_get_room_and_still_leave_some_for_the_code() -> None:
    page = "\n".join(f"<p>The words of line {'abcdefgh'[n % 8]} go on and on.</p>" * 1 for n in range(8))
    long = "".join(f"<p>{'word ' * 30}{chr(97 + n % 26) * 5}</p>" for n in range(60))
    room = ReadingRoom()
    assert len(room.take("web/app/page.tsx", page).text) < MAX_SITE_CHARS
    kept = [room.take(p, long) for p in ("web/app/landing.tsx", "web/app/marketing.tsx")]
    assert [(len(f.text), f.cut) for f in kept] == [(MAX_SITE_CHARS, True), (MAX_SITE_CHARS, True)]
    docs = [room.take(f"docs/{n}.md", "d" * 9_000) for n in range(3)]
    assert sum(len(f.text) for f in docs) <= MAX_DOCS_CHARS
    assert room.left("web/app/home.tsx") <= MAX_PRODUCT_CHARS
    assert room.left("src/pay.ts") > 0
