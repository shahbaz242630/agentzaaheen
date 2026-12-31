"""Made-up repositories for trying the scout: each one is hard in its own way (``tools.scout_repeat``).

Every product, name and sentence here is invented. A sample is only paths and
texts; :func:`bundle_of` and :func:`profile_of` read it by the same rules as a
real repository on GitHub, so the model gets what it would get in a real run.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import PurePosixPath

from agentzaaheen.core.sdk import (
    Language,
    RepoBundle,
    RepoProfile,
    detect,
    pick_code,
    pick_files,
    pick_manifests,
)
from agentzaaheen.core.sdk.repo_files import MAX_PATHS, ReadingRoom, is_secret_path

READ_AT = datetime(2027, 1, 1, tzinfo=UTC)  # a sample never changes, so neither does this
Files = Mapping[str, str]

CLEAR_README = {
    "README.md": """# Potting Bench

Potting Bench is a watering diary for people who keep many house plants.

It is for plant collectors in small flats who lose track of which plant had water.
Plants die because nobody remembers when each one was last watered.

## What you can do
- Log each watering with one tap
- See which plants are thirsty today
- Share a plant list with a neighbour while you travel
- Keep a photo history of every plant

It is not a plant shop and gives no medical advice.
""",
    "package.json": '{"name": "potting-bench", "dependencies": {"next": "16", "@supabase/supabase-js": "2"}}',
    "app/page.tsx": "export default function Home() { return <main><Diary /></main>; }",
    "app/sign-up/page.tsx": "export default function SignUp() { return <Form />; }",
    "vercel.json": "{}",
    ".github/workflows/ci.yml": "on: push\njobs: {}",
}

NO_README = {
    "package.json": '{"name": "tide-desk", "dependencies": {"react": "19"}}',
    "web/app/landing.tsx": """export const HERO = {
  headline: "Tide times and mooring notes for harbour masters.",
  lead: "See every boat that is due today, and who has paid for the night.",
};
export const STEPS = [
  { title: "Add your berths", body: "Draw the harbour once and name each berth." },
  { title: "Log arrivals", body: "Write down a boat as it comes in, even without a signal." },
];""",
    "web/app/page.tsx": "export default function Home() { return <Landing />; }",
    "Dockerfile": "FROM node:24\n",
}

PLANNED_MIXED = {
    "README.md": """# Pantry Pal

Pantry Pal keeps track of the food in a family kitchen.

## Features
- Food tracker with best-before dates
- Shopping list from what is missing

## Roadmap
- Meal planner for the week
- Voice notes
""",
    "web/app/landing.tsx": """export const HERO = {
  headline: "The calm kitchen for busy families.",
  lead: "Pantry Pal tracks your food, shares your lists and plans your meals.",
};
export const PARTS = [
  { name: "Food tracker", status: "Live", live: true, body: "Know what is in the cupboard, and until when." },
  { name: "Shared Lists", status: "Soon", live: false, body: "One shopping list for the whole house." },
  { name: "Recipe Follow-up", status: "Soon", live: false, body: "Ideas for cooking what is left." },
];""",
    "web/app/page.tsx": "export default function Home() { return <Landing />; }",
    "package.json": '{"name": "pantry-pal", "dependencies": {"react": "19", "firebase": "12"}}',
}

INVOICING = {
    "README.md": """# Slate Ledger

Slate Ledger writes and chases invoices for freelance builders.

Built on: Next.js, Supabase Auth, Paddle.

## Today
- Write an invoice from a finished job
- Send a polite reminder when an invoice is late
- See which customers still owe money
""",
    "package.json": '{"name": "slate-ledger", "dependencies": {"next": "16", "@supabase/ssr": "1"}}',
    "app/page.tsx": "export default function Home() { return <Ledger />; }",
    "src/products/invoice-reminders/product.ts": "export const product = 'invoice-reminders';",
    "src/products/invoice-reminders/send.ts": "export async function send() {}",
    "supabase/config.toml": "",
}

SMALL_LIBRARY = {
    "README.md": """# tinyroman

A small Python library that turns whole numbers into Roman numerals and back.

    from tinyroman import to_roman

It has no dependencies and works on Python 3.12 and later.
""",
    "pyproject.toml": '[project]\nname = "tinyroman"\ndescription = "Roman numerals, both ways"\n',
    "src/tinyroman/__init__.py": "def to_roman(n): ...",
    "tests/test_tinyroman.py": "def test_four(): ...",
}

ONLY_CODE = {  # nothing says what it is: the brief must say so, not guess
    "src/main.go": "package main\n",
    "go.mod": "module example.org/quiet\n",
    "deploy/uptime.sh": "# restart the server when the uptime check fails\n",
}

SAMPLES: Mapping[str, Files] = {
    "clear-readme": CLEAR_README,
    "no-readme": NO_README,
    "planned-mixed": PLANNED_MIXED,
    "invoicing": INVOICING,
    "small-library": SMALL_LIBRARY,
    "only-code": ONLY_CODE,
}


# Which language a file counts for, as GitHub's bar does; the common ones are enough for a trial.
_LANGUAGES = {
    ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript",
    ".mjs": "JavaScript", ".py": "Python", ".go": "Go", ".rs": "Rust", ".swift": "Swift",
    ".kt": "Kotlin", ".dart": "Dart",
    ".rb": "Ruby", ".php": "PHP", ".java": "Java", ".cs": "C#", ".css": "CSS", ".html": "HTML",
    ".vue": "Vue", ".svelte": "Svelte", ".astro": "Astro", ".sql": "PLpgSQL",
}  # fmt: skip


def bundle_of(repo: str, files: Files) -> RepoBundle:
    """What the scout reads of these files: the same choice and the same limits as for GitHub."""
    paths = [p for p in files if not is_secret_path(p)]
    room = ReadingRoom()
    read = [room.take(p, files[p]) for p in pick_files(paths[:MAX_PATHS]) if room.left(p) > 0]
    return RepoBundle(
        repo=repo,
        branch="main",
        paths=tuple(paths[:MAX_PATHS]),
        total_files=len(paths),
        secret_files=len(files) - len(paths),
        files=tuple(f for f in read if f.text),
        read_at=READ_AT,
    )


def profile_of(repo: str, files: Files, sizes: Mapping[str, int] | None = None) -> RepoProfile:
    """The services code finds in these files, and their languages by size (``sizes``, else the texts')."""
    paths = [p for p in files if not is_secret_path(p)]
    texts = {p: files[p] for p in dict.fromkeys([*pick_manifests(paths), *pick_code(paths)])}
    counted: Counter[str] = Counter()
    for path in paths:
        if (language := _LANGUAGES.get(PurePosixPath(path).suffix)) is not None:
            counted[language] += len(files[path]) if sizes is None else sizes[path]
    return RepoProfile(
        repo=repo,
        branch="main",
        languages=tuple(
            Language(name=n, bytes=b) for n, b in sorted(counted.items(), key=lambda c: (-c[1], c[0]))
        ),
        providers=detect(paths, texts),
        files_read=len(texts),
        changed_at=None,
        read_at=READ_AT,
    )
